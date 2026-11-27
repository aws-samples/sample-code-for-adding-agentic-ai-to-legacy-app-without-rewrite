// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import type { ToolCall } from './api';

/** One finished turn, as the Invoke API's worker pushes it (`turn_result_message`). */
export interface TurnMessage {
  type: 'turn';
  turnId: string;
  status: 'done' | 'failed';
  reply?: string;
  toolCalls?: ToolCall[];
  conversationId?: string;
  error?: string;
  /** Too big for one WebSocket message: read the turn instead. */
  fetch?: boolean;
}

/** The subprotocol the server answers with; the token rides beside it as `bearer.<token>`. */
const PROTOCOL = 'orderdesk.v1';
const OPEN = 1;

type SocketFactory = (url: string, protocols: string[]) => WebSocket;

/**
 * The answer channel: one WebSocket per signed-in tab, which the Invoke API's worker pushes each
 * finished turn down. It only listens.
 *
 * A browser cannot put an Authorization header on a WebSocket, and a token in the URL ends up in
 * logs, so the rep's access token is offered as a subprotocol and validated on `$connect`
 * (`answer_socket/index.py`). The server remembers the connection until that token expires, so a
 * socket opened with an older token is reopened with the current one before the next turn.
 */
export class AnswerSocket {
  private ws: WebSocket | null = null;
  private accessToken = '';
  private opening: Promise<void> | null = null;
  private settle: { resolve: () => void; reject: (e: Error) => void } | null = null;
  private closedByUs = false;
  private readonly waiters = new Map<string, (m: TurnMessage) => void>();
  private readonly early = new Map<string, TurnMessage>();
  private readonly reconnectListeners = new Set<() => void>();

  constructor(
    private readonly url: string,
    private readonly open: SocketFactory = (u, p) => new WebSocket(u, p),
  ) {}

  /** Resolve once a socket authenticated with `accessToken` is open, opening it if needed. */
  ready(accessToken: string): Promise<void> {
    if (this.ws && this.ws.readyState === OPEN && this.accessToken === accessToken) {
      return Promise.resolve();
    }
    if (this.opening && this.accessToken === accessToken) return this.opening;
    this.closedByUs = false;
    // Replacing a socket that is still opening (the token was renewed meanwhile): whoever waits on
    // it, such as a Send, waits on the replacement instead. A closed socket never opens, so its
    // promise would otherwise never settle.
    const waiting = this.opening ? this.settle : null;
    if (this.ws) {
      // A different token, or a socket that closed: replace it.
      this.ws.onclose = null;
      this.ws.onopen = null;
      this.ws.close();
    }
    const reconnecting = this.ws !== null;
    this.accessToken = accessToken;
    this.opening = new Promise<void>((resolve, reject) => {
      this.settle = { resolve, reject };
      const ws = this.open(this.url, [PROTOCOL, `bearer.${accessToken}`]);
      this.ws = ws;
      ws.onmessage = (event) => this.receive(event.data);
      ws.onopen = () => {
        this.opening = null;
        resolve();
        if (reconnecting) this.reconnectListeners.forEach((listener) => listener());
      };
      ws.onclose = () => {
        if (this.opening) {
          // Never opened: a refused token, or no network.
          this.opening = null;
          reject(new Error('The assistant is not reachable right now. Please try again.'));
          return;
        }
        // Dropped while open (idle timeout, network). Reopen only if a turn is waiting on it.
        if (!this.closedByUs && this.waiters.size > 0) {
          this.ready(this.accessToken).catch(() => undefined);
        }
      };
    });
    if (waiting) this.opening.then(waiting.resolve, waiting.reject);
    return this.opening;
  }

  /** The pushed answer for `turnId`, or null if none arrives within `timeoutMs`. */
  wait(turnId: string, timeoutMs: number): Promise<TurnMessage | null> {
    const arrived = this.early.get(turnId);
    if (arrived) {
      this.early.delete(turnId);
      return Promise.resolve(arrived);
    }
    return new Promise((resolve) => {
      const timer = setTimeout(() => {
        this.waiters.delete(turnId);
        resolve(null);
      }, timeoutMs);
      this.waiters.set(turnId, (message) => {
        clearTimeout(timer);
        this.waiters.delete(turnId);
        resolve(message);
      });
    });
  }

  /** Hand in an answer obtained another way (a catch-up read), as if it had been pushed. */
  deliver(message: TurnMessage): void {
    const waiter = this.waiters.get(message.turnId);
    if (waiter) waiter(message);
  }

  /** Called after the socket had to reopen: a push may have been missed while it was down. */
  onReconnect(listener: () => void): () => void {
    this.reconnectListeners.add(listener);
    return () => this.reconnectListeners.delete(listener);
  }

  close(): void {
    this.closedByUs = true;
    this.ws?.close();
    this.ws = null;
  }

  private receive(data: unknown): void {
    let message: TurnMessage;
    try {
      message = JSON.parse(String(data)) as TurnMessage;
    } catch {
      return;
    }
    if (message?.type !== 'turn' || !message.turnId) return;
    const waiter = this.waiters.get(message.turnId);
    if (waiter) {
      waiter(message);
    } else {
      // Pushed before the submit's response came back (or for another tab's turn): keep it briefly.
      this.early.set(message.turnId, message);
      setTimeout(() => this.early.delete(message.turnId), 120_000);
    }
  }
}
