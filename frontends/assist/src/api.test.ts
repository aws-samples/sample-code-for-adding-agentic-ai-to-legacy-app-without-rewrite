// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { agentStatus, sendChat, summariseResult, toolResultLooksLikeError } from './api';
import type { AppConfig } from './config';
import { AnswerSocket } from './socket';
import { FakeWebSocket, fakeSocketFactory } from './tests/fakeSocket';

const cfg: AppConfig = {
  region: 'us-west-2',
  userPoolId: 'p',
  clientId: 'c',
  cognitoDomain: 'https://d',
  invokeApiUrl: 'https://api.example.com/chat',
  answerWebSocketUrl: 'wss://socket.example.com/live',
};

beforeEach(() => FakeWebSocket.reset());
afterEach(() => vi.restoreAllMocks());

type Call = { url: string; init?: RequestInit };

/** Answer successive fetch calls in order (a function answer may throw), and record them. */
function fetchSequence(...answers: (Response | (() => Response))[]) {
  const calls: Call[] = [];
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({ url, init });
      const next = answers.shift();
      if (!next) throw new Error(`unexpected extra fetch to ${url}`);
      return typeof next === 'function' ? next() : next;
    }),
  );
  return calls;
}

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });
const header = (c: Call, name: string) => (c.init?.headers as Record<string, string>)[name];
const accepted = (turnId = 'turn-1') =>
  json({ turnId, conversationId: 's1', status: 'pending' }, 202);
const done = (extra = {}) => ({
  type: 'turn',
  turnId: 'turn-1',
  status: 'done',
  reply: 'hi',
  ...extra,
});

/** Push `message` down the socket the moment the POST has been answered. */
function pushAfterSubmit(message: unknown) {
  const waitForSubmit = setInterval(() => {
    const posted = (vi.mocked(fetch).mock.calls as [string, RequestInit?][]).some(
      ([, init]) => init?.method === 'POST',
    );
    if (posted) {
      clearInterval(waitForSubmit);
      setTimeout(() => FakeWebSocket.latest().push(message), 0);
    }
  }, 1);
}

describe('sendChat', () => {
  it('opens the socket first, POSTs the turn with a fresh key, and takes the pushed answer', async () => {
    const socket = new AnswerSocket(cfg.answerWebSocketUrl, fakeSocketFactory);
    const calls = fetchSequence(accepted());
    pushAfterSubmit(done({ toolCalls: [{ tool: 't' }], conversationId: 's1' }));

    const res = await sendChat(cfg, 'AT', 'hello', null, socket);

    expect(res).toEqual({ reply: 'hi', toolCalls: [{ tool: 't' }], conversationId: 's1' });
    // The token rides as a subprotocol, beside the one the server answers with; never in the URL.
    expect(FakeWebSocket.latest().url).toBe(cfg.answerWebSocketUrl);
    expect(FakeWebSocket.latest().protocols).toEqual(['orderdesk.v1', 'bearer.AT']);
    // One request: the answer came down the socket, nothing polled.
    expect(calls).toHaveLength(1);
    expect(calls[0].url).toBe(cfg.invokeApiUrl);
    expect(calls[0].init?.method).toBe('POST');
    expect(header(calls[0], 'authorization')).toBe('Bearer AT');
    expect(header(calls[0], 'idempotency-key')).toMatch(/^[0-9a-f-]{36}$/);
    // The key is a separate datum, never part of the user message.
    expect(JSON.parse(calls[0].init?.body as string)).toEqual({
      userMessage: 'hello',
      conversationId: null,
    });
  });

  it('each Send gets its own key', async () => {
    const socket = new AnswerSocket(cfg.answerWebSocketUrl, fakeSocketFactory);
    const calls = fetchSequence(accepted('turn-1'), accepted('turn-2'));
    pushAfterSubmit(done());
    await sendChat(cfg, 'AT', 'one', null, socket);
    pushAfterSubmit(done({ turnId: 'turn-2' }));
    await sendChat(cfg, 'AT', 'two', null, socket);
    expect(header(calls[0], 'idempotency-key')).not.toBe(header(calls[1], 'idempotency-key'));
  });

  it('asks again with the SAME key when the first POST gets no response at all', async () => {
    const socket = new AnswerSocket(cfg.answerWebSocketUrl, fakeSocketFactory);
    const calls = fetchSequence(() => {
      throw new TypeError('network down');
    }, accepted());
    pushAfterSubmit(done());
    await sendChat(cfg, 'AT', 'hello', null, socket);
    expect(calls).toHaveLength(2);
    expect(header(calls[1], 'idempotency-key')).toBe(header(calls[0], 'idempotency-key'));
  });

  it('says the outcome is unknown when the second POST gets no response either', async () => {
    const socket = new AnswerSocket(cfg.answerWebSocketUrl, fakeSocketFactory);
    const down = () => {
      throw new TypeError('network down');
    };
    const calls = fetchSequence(down, down);
    await expect(sendChat(cfg, 'AT', 'x', null, socket)).rejects.toThrow(/may already have acted/);
    expect(calls).toHaveLength(2);
  });

  it('after a lost response, a refused resend still says the outcome is unknown', async () => {
    // The resend's refusal (a throttle, or a "try again" of its own) describes the resend only: the
    // first POST may have been accepted and be running.
    const down = () => {
      throw new TypeError('network down');
    };
    for (const refusal of [
      new Response('{"message":"Too Many Requests"}', { status: 429 }),
      json({ error: 'The assistant is temporarily unavailable. Please try again.' }, 502),
    ]) {
      FakeWebSocket.reset();
      const socket = new AnswerSocket(cfg.answerWebSocketUrl, fakeSocketFactory);
      fetchSequence(down, refusal);
      await expect(sendChat(cfg, 'AT', 'x', null, socket)).rejects.toThrow(
        /may already have acted.*Check the order/,
      );
    }
  });

  it("after a lost response, the API's refusal of the request itself is shown as is", async () => {
    const socket = new AnswerSocket(cfg.answerWebSocketUrl, fakeSocketFactory);
    const down = () => {
      throw new TypeError('network down');
    };
    fetchSequence(down, json({ error: "missing 'userMessage'" }, 400));
    await expect(sendChat(cfg, 'AT', 'x', null, socket)).rejects.toThrow(/missing 'userMessage'/);
  });

  it('takes an answer pushed before the POST response came back', async () => {
    const socket = new AnswerSocket(cfg.answerWebSocketUrl, fakeSocketFactory);
    fetchSequence(() => {
      FakeWebSocket.latest().push(done({ reply: 'early' }));
      return accepted();
    });
    expect((await sendChat(cfg, 'AT', 'hello', null, socket)).reply).toBe('early');
  });

  it('reads the turn once when no push arrives in time', async () => {
    const socket = new AnswerSocket(cfg.answerWebSocketUrl, fakeSocketFactory);
    const calls = fetchSequence(
      accepted(),
      json({ status: 'done', reply: 'read', conversationId: 's1' }),
    );
    const res = await sendChat(cfg, 'AT', 'hello', null, socket, { timeoutMs: 5 });
    expect(res.reply).toBe('read');
    expect(calls[1].url).toBe(`${cfg.invokeApiUrl}/turn-1`);
    expect(header(calls[1], 'authorization')).toBe('Bearer AT');
  });

  it('says the outcome is unknown if the turn is still pending by then', async () => {
    const socket = new AnswerSocket(cfg.answerWebSocketUrl, fakeSocketFactory);
    fetchSequence(accepted(), json({ status: 'pending' }));
    await expect(sendChat(cfg, 'AT', 'x', null, socket, { timeoutMs: 5 })).rejects.toThrow(
      /may already have acted.*Check the order/,
    );
  });

  it('reads the turn when the answer was too big to push', async () => {
    const socket = new AnswerSocket(cfg.answerWebSocketUrl, fakeSocketFactory);
    fetchSequence(accepted(), json({ status: 'done', reply: 'the long one' }));
    pushAfterSubmit({ type: 'turn', turnId: 'turn-1', status: 'done', fetch: true });
    expect((await sendChat(cfg, 'AT', 'x', null, socket)).reply).toBe('the long one');
  });

  it('a push missed while the socket reconnected is read from the turn', async () => {
    const socket = new AnswerSocket(cfg.answerWebSocketUrl, fakeSocketFactory);
    fetchSequence(accepted(), json({ status: 'done', reply: 'caught up' }));
    pushAfterSubmit(null); // nothing is pushed; instead the connection drops
    const turn = sendChat(cfg, 'AT', 'x', null, socket);
    await vi.waitFor(() => expect(vi.mocked(fetch).mock.calls).toHaveLength(1));
    FakeWebSocket.latest().drop();
    expect((await turn).reply).toBe('caught up');
    expect(FakeWebSocket.instances).toHaveLength(2);
  });

  it('surfaces a failed turn with its message', async () => {
    const socket = new AnswerSocket(cfg.answerWebSocketUrl, fakeSocketFactory);
    fetchSequence(accepted());
    pushAfterSubmit({
      type: 'turn',
      turnId: 'turn-1',
      status: 'failed',
      error: 'Check the order.',
    });
    await expect(sendChat(cfg, 'AT', 'x', null, socket)).rejects.toThrow(/Check the order/);
  });

  it("shows a first submit's own 'try again': the API knows that turn never started", async () => {
    const socket = new AnswerSocket(cfg.answerWebSocketUrl, fakeSocketFactory);
    fetchSequence(
      json({ error: 'The assistant is temporarily unavailable. Please try again.' }, 502),
    );
    await expect(sendChat(cfg, 'AT', 'x', null, socket)).rejects.toThrow(/Please try again/);
  });
  it("prefers the API's own message when the POST is refused", async () => {
    const socket = new AnswerSocket(cfg.answerWebSocketUrl, fakeSocketFactory);
    fetchSequence(json({ error: 'This Idempotency-Key was already used.' }, 409));
    await expect(sendChat(cfg, 'AT', 'x', null, socket)).rejects.toThrow(/already used/);
  });

  it('says the outcome is unknown when the POST fails with a bare 5xx (the turn may be running)', async () => {
    const socket = new AnswerSocket(cfg.answerWebSocketUrl, fakeSocketFactory);
    fetchSequence(new Response('no', { status: 502 }));
    await expect(sendChat(cfg, 'AT', 'x', null, socket)).rejects.toThrow(
      /may already have acted.*Check the order/,
    );
  });
  it('throws with the status code when the POST is refused without a message', async () => {
    const socket = new AnswerSocket(cfg.answerWebSocketUrl, fakeSocketFactory);
    fetchSequence(new Response('no', { status: 403 }));
    await expect(sendChat(cfg, 'AT', 'x', null, socket)).rejects.toThrow(/HTTP 403/);
  });
  it('says the outcome is unknown when the read of an accepted turn fails without a message', async () => {
    const socket = new AnswerSocket(cfg.answerWebSocketUrl, fakeSocketFactory);
    fetchSequence(accepted(), new Response('no', { status: 500 }));
    await expect(sendChat(cfg, 'AT', 'x', null, socket, { timeoutMs: 5 })).rejects.toThrow(
      /may already have acted.*Check the order/,
    );
  });

  it('says the outcome is unknown if an accepted POST carries no readable turn ID', async () => {
    const socket = new AnswerSocket(cfg.answerWebSocketUrl, fakeSocketFactory);
    fetchSequence(json({ status: 'pending' }, 202));
    await expect(sendChat(cfg, 'AT', 'x', null, socket)).rejects.toThrow(
      /may already have acted.*Check the order/,
    );
  });
  it('says the outcome is unknown when the read of an accepted turn gets no response at all', async () => {
    const socket = new AnswerSocket(cfg.answerWebSocketUrl, fakeSocketFactory);
    fetchSequence(accepted(), () => {
      throw new TypeError('Failed to fetch');
    });
    await expect(sendChat(cfg, 'AT', 'x', null, socket, { timeoutMs: 5 })).rejects.toThrow(
      /may already have acted.*Check the order/,
    );
  });

  it('sends nothing if the socket cannot open (the answer would have nowhere to go)', async () => {
    FakeWebSocket.refuse = true;
    const socket = new AnswerSocket(cfg.answerWebSocketUrl, fakeSocketFactory);
    const calls = fetchSequence();
    await expect(sendChat(cfg, 'AT', 'x', null, socket)).rejects.toThrow(/not reachable/);
    expect(calls).toHaveLength(0);
  });

  it('reopens the socket with the current token after the token was renewed', async () => {
    const socket = new AnswerSocket(cfg.answerWebSocketUrl, fakeSocketFactory);
    fetchSequence(accepted('turn-1'), accepted('turn-2'));
    pushAfterSubmit(done());
    await sendChat(cfg, 'OLD', 'one', null, socket);
    pushAfterSubmit(done({ turnId: 'turn-2' }));
    await sendChat(cfg, 'NEW', 'two', null, socket);
    expect(FakeWebSocket.instances.map((s) => s.protocols[1])).toEqual([
      'bearer.OLD',
      'bearer.NEW',
    ]);
  });
});

describe('agentStatus', () => {
  it('is online only when the Invoke API says so', async () => {
    const calls = fetchSequence(json({ agent: 'online' }), json({ agent: 'offline' }));
    await expect(agentStatus(cfg, 'AT')).resolves.toBe('online');
    await expect(agentStatus(cfg, 'AT')).resolves.toBe('offline');
    expect(calls[0].url).toBe(cfg.invokeApiUrl);
    expect(calls[0].init?.method).toBeUndefined();
    expect(header(calls[0], 'authorization')).toBe('Bearer AT');
  });

  it('is unknown, not offline, when the check itself fails', async () => {
    fetchSequence(
      new Response('no', { status: 502 }),
      () => {
        throw new TypeError('network down');
      },
      json({ something: 'else' }),
    );
    await expect(agentStatus(cfg, 'AT')).resolves.toBe('unknown');
    await expect(agentStatus(cfg, 'AT')).resolves.toBe('unknown');
    await expect(agentStatus(cfg, 'AT')).resolves.toBe('unknown');
  });
});

describe('helpers', () => {
  it('summariseResult joins MCP text parts and truncates', () => {
    expect(summariseResult([{ text: 'a' }, { text: 'b' }])).toBe('a b');
    expect(summariseResult('x'.repeat(700)).endsWith('…')).toBe(true);
  });

  it('toolResultLooksLikeError detects forbidden/error text', () => {
    expect(toolResultLooksLikeError([{ text: 'forbidden' }])).toBe(true);
    expect(toolResultLooksLikeError([{ text: '{"status":"shipped"}' }])).toBe(false);
  });
});
