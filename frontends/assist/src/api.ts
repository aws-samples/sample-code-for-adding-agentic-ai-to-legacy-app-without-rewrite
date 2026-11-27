// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import type { AppConfig } from './config';
import type { AnswerSocket, TurnMessage } from './socket';

export interface ToolCall {
  tool: string;
  input?: unknown;
  result?: unknown;
}

export interface ChatResponse {
  reply: string;
  toolCalls: ToolCall[];
  conversationId: string;
}

export interface SendOptions {
  /** How long to wait for the pushed answer before reading the turn once. */
  timeoutMs?: number;
}

interface TurnState extends Partial<ChatResponse> {
  turnId?: string;
  status?: 'pending' | 'done' | 'failed';
  error?: string;
}

/**
 * The server answers first: it records a 90 s deadline on each turn and reports a turn past it as failed.
 * Past this, the SPA reads the turn once rather than waiting on a push that is not coming.
 */
const DEFAULT_TIMEOUT_MS = 100_000;

/** The Invoke API's own wording for a turn that may have started (`_OUTCOME_UNKNOWN`). */
const UNKNOWN_OUTCOME =
  'The assistant did not finish this turn, and it may already have acted. ' +
  'Check the order before you ask again.';

function headers(accessToken: string): Record<string, string> {
  return { 'content-type': 'application/json', authorization: `Bearer ${accessToken}` };
}

/**
 * Is the agent online? The Invoke API looks for a Runtime by name; nothing is configured.
 *
 * Only an explicit answer counts. A failed check (a network blip, a 5xx) is 'unknown', and the caller
 * keeps what it knew: a blip must not take a working chat, and its conversation, off the screen.
 */
export async function agentStatus(
  cfg: AppConfig,
  accessToken: string,
): Promise<'online' | 'offline' | 'unknown'> {
  try {
    const resp = await fetch(cfg.invokeApiUrl, {
      headers: headers(accessToken),
      // Always ask: this answer changes the moment a Runtime is created or deleted.
      cache: 'no-store',
    });
    if (!resp.ok) return 'unknown';
    const body = (await resp.json()) as { agent?: string };
    return body.agent === 'online' || body.agent === 'offline' ? body.agent : 'unknown';
  } catch {
    return 'unknown';
  }
}

/** Read a turn once: the catch-up for a push that was missed or too big to send. */
async function readTurn(cfg: AppConfig, accessToken: string, turnId: string): Promise<TurnState> {
  let resp: Response;
  try {
    resp = await fetch(`${cfg.invokeApiUrl}/${encodeURIComponent(turnId)}`, {
      headers: headers(accessToken),
    });
  } catch {
    // No response at all. The turn was accepted, so it may be running.
    throw new Error(UNKNOWN_OUTCOME);
  }
  const body = (await resp.json().catch(() => ({}))) as TurnState;
  if (!resp.ok) {
    // Prefer the API's own message. Without one, all that is known is that the turn was accepted, so
    // it may be running: never a bare status code.
    throw new Error(body.error || UNKNOWN_OUTCOME);
  }
  return body;
}

/**
 * Run one turn: POST it to the Invoke API, then take the answer from the answer socket.
 *
 * The turn is not tied to one request/response. Its length is the model's to decide, and an HTTP API
 * holds a request open for at most 30 s, so `POST /chat` only accepts the turn (202 + turnId) and the
 * Invoke API's worker pushes the answer down the socket when the turn is done. The socket is open
 * before the POST, so the push always has somewhere to go.
 *
 * Each Send carries an `Idempotency-Key`, minted here and sent as a header beside the user message.
 * If the POST's response is lost, the request is sent again with the same key, and the Invoke API
 * answers with the turn it already started instead of starting a second turn. Downstream, the
 * refund's own key is derived from it.
 */
export async function sendChat(
  cfg: AppConfig,
  accessToken: string,
  userMessage: string,
  conversationId: string | null,
  socket: AnswerSocket,
  opts: SendOptions = {},
): Promise<ChatResponse> {
  await socket.ready(accessToken);

  const submissionIdempotencyKey = crypto.randomUUID();
  const submit = () =>
    fetch(cfg.invokeApiUrl, {
      method: 'POST',
      headers: { ...headers(accessToken), 'idempotency-key': submissionIdempotencyKey },
      body: JSON.stringify({ userMessage, conversationId }),
    });
  let resp: Response;
  let resent = false;
  try {
    resp = await submit();
  } catch {
    // No response at all: the turn may or may not have been accepted. The same key makes asking
    // again safe — an accepted turn is answered with its turn, never started twice.
    resent = true;
    try {
      resp = await submit();
    } catch {
      // Still nothing: the first request may have been accepted and be running now.
      throw new Error(UNKNOWN_OUTCOME);
    }
  }
  const turn = (await resp.json().catch(() => ({}))) as TurnState;
  if (!resp.ok) {
    // The API's own message says whether the turn started. After a lost first response, only the API's
    // 4xx refusal of the request itself (a bad body, the same for both sends) is also the first
    // attempt's answer; anything else may describe the resend alone, while the first attempt runs. A
    // 5xx without a message is API Gateway's, for a function that died mid-request, possibly after it
    // recorded and handed off the turn.
    if (turn.error && (!resent || resp.status < 500)) throw new Error(turn.error);
    if (resent || resp.status >= 500) throw new Error(UNKNOWN_OUTCOME);
    throw new Error(`The assistant request failed (HTTP ${resp.status}).`);
  }
  if (!turn.turnId) {
    // A 2xx is an accepted turn; only its body was lost (or never read). It may be running.
    throw new Error(UNKNOWN_OUTCOME);
  }
  const turnId = turn.turnId;

  // A push missed while the socket was reconnecting is read from the turn instead.
  const stopListening = socket.onReconnect(() => {
    readTurn(cfg, accessToken, turnId)
      .then((state) => {
        if (state.status === 'done' || state.status === 'failed') {
          socket.deliver({ type: 'turn', turnId, ...state } as TurnMessage);
        }
      })
      .catch(() => undefined);
  });
  let answer: TurnState | null;
  try {
    // A replayed Send may already be finished: read it rather than wait for a push that went earlier.
    answer =
      turn.status && turn.status !== 'pending'
        ? await readTurn(cfg, accessToken, turnId)
        : await socket.wait(turnId, opts.timeoutMs ?? DEFAULT_TIMEOUT_MS);
  } finally {
    stopListening();
  }
  if (answer === null || (answer as TurnMessage).fetch) {
    answer = await readTurn(cfg, accessToken, turnId);
  }

  if (answer.status === 'failed') {
    throw new Error(answer.error || 'The assistant could not complete the turn.');
  }
  if (answer.status !== 'done') {
    // Accepted, so it may still be running and may yet act: same wording as the API's.
    throw new Error(UNKNOWN_OUTCOME);
  }
  return {
    reply: answer.reply ?? '',
    toolCalls: Array.isArray(answer.toolCalls) ? (answer.toolCalls as ToolCall[]) : [],
    // Fall back through the submit response, then the caller's own id, so a turn never loses the
    // conversation it belongs to.
    conversationId: answer.conversationId || turn.conversationId || conversationId || '',
  };
}

/** Heuristic: does a tool-call result look like an error/denial (for distinct rendering)? */
export function toolResultLooksLikeError(result: unknown): boolean {
  const text = JSON.stringify(result ?? '').toLowerCase();
  return /error|forbidden|denied|unauthor|not authorized|refused/.test(text);
}

/** Compact a tool result to a short display string. */
export function summariseResult(result: unknown): string {
  if (result == null) return '';
  let text: string;
  if (typeof result === 'string') {
    text = result;
  } else if (Array.isArray(result)) {
    // MCP tool results are often [{ text: "..." }]
    text = result
      .map((p) =>
        p && typeof p === 'object' && 'text' in p
          ? String((p as { text: unknown }).text)
          : JSON.stringify(p),
      )
      .join(' ');
  } else {
    text = JSON.stringify(result);
  }
  return text.length > 600 ? `${text.slice(0, 600)}…` : text;
}
