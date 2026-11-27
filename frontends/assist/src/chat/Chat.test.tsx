// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

// eslint-disable-next-line @typescript-eslint/no-explicit-any
let mockAuth: any;
vi.mock('react-oidc-context', () => ({ useAuth: () => mockAuth }));

import Chat from './Chat';
import { ConfigProvider, type AppConfig } from '../config';
import { FakeWebSocket } from '../tests/fakeSocket';

const cfg: AppConfig = {
  region: 'us-west-2',
  userPoolId: 'p',
  clientId: 'c',
  cognitoDomain: 'https://d.auth.us-west-2.amazoncognito.com',
  invokeApiUrl: 'https://api.example.com/chat',
  answerWebSocketUrl: 'wss://socket.example.com/live',
};

function renderChat() {
  return render(
    <ConfigProvider value={cfg}>
      <Chat />
    </ConfigProvider>,
  );
}

function jsonResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status });
}

/**
 * A turn is a POST that returns a turn ID, then the answer pushed down the socket: the mock answers
 * the POST and pushes the finished turn carrying `body`.
 */
function mockTurn(body: Record<string, unknown>) {
  const fetchMock = vi.fn(async (_url: string, init?: RequestInit) => {
    if (init?.method !== 'POST') throw new Error('only the submit should be fetched');
    setTimeout(
      () =>
        FakeWebSocket.latest().push({ type: 'turn', turnId: 'turn-1', status: 'done', ...body }),
      0,
    );
    return jsonResponse({ turnId: 'turn-1', conversationId: 's1', status: 'pending' }, 202);
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

/** The submits: one per turn. */
function submits(fetchMock: { mock: { calls: unknown[] } }) {
  return (fetchMock.mock.calls as [string, RequestInit | undefined][]).filter(
    ([, init]) => init?.method === 'POST',
  );
}

beforeEach(() => {
  mockAuth = { user: { access_token: 'AT' } };
  vi.restoreAllMocks();
  FakeWebSocket.reset();
  vi.stubGlobal('WebSocket', FakeWebSocket);
});

describe('Chat', () => {
  it('shows starter suggestions before any message', () => {
    renderChat();
    expect(screen.getByText(/try asking/i)).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: /look up an order and explain its status/i }),
    ).toBeInTheDocument();
  });

  it('renders the reply and model-reported tool trace with an operation label', async () => {
    const fetchMock = mockTurn({
      reply: 'Order 10473 is shipped.',
      toolCalls: [
        {
          tool: 'orderdesk-api-target___get_orders',
          input: { order_id: 10473 },
          result: [{ text: '{"status":"shipped"}' }],
        },
      ],
      conversationId: 's1',
    });
    renderChat();
    await userEvent.type(screen.getByLabelText('Message'), 'status of 10473?');
    await userEvent.click(screen.getByRole('button', { name: /send/i }));

    expect(await screen.findByText(/order 10473 is shipped/i)).toBeInTheDocument();
    const init = submits(fetchMock)[0][1];
    expect((init?.headers as Record<string, string>).authorization).toBe('Bearer AT');
    expect((init?.headers as Record<string, string>)['idempotency-key']).toBeTruthy();
    // The answer came down the socket the chat opened, not from a poll.
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(FakeWebSocket.latest().url).toBe(cfg.answerWebSocketUrl);
    expect(screen.getByText(/1 model-reported tool call/i)).toHaveTextContent(/not an audit log/i);
    // The UI operation label exactly, never the Gateway's `<target>___<operation>` qualified name.
    expect(screen.getByText('get_orders')).toBeInTheDocument();
    expect(screen.queryByText(/orderdesk-api-target___/)).not.toBeInTheDocument();
  });

  it('issues a refund directly in one turn (no confirmation step)', async () => {
    const fetchMock = mockTurn({
      reply: 'Refund issued: $12.00 on order 10473.',
      toolCalls: [
        {
          tool: 'orderdesk-api-target___post_orders_refunds',
          input: { amount: 12 },
          result: [{ text: 'issued' }],
        },
      ],
      conversationId: 's1',
    });
    renderChat();
    await userEvent.type(screen.getByLabelText('Message'), 'refund the $12 shipping on 10473');
    await userEvent.click(screen.getByRole('button', { name: /send/i }));

    expect(await screen.findByText(/refund issued/i)).toBeInTheDocument();
    // No confirmation affordance exists any more — the agent acts on the instruction directly.
    expect(screen.queryByRole('button', { name: /yes, proceed/i })).toBeNull();
    // One submitted turn, not two: the refund is not preceded by a confirmation round trip.
    expect(submits(fetchMock)).toHaveLength(1);
  });

  it('tags a tool call whose result looks like a denial as an error in the trace', async () => {
    mockTurn({
      reply:
        'The AnyCompany OrderDesk system refused the refund; your account may not be authorized.',
      toolCalls: [
        {
          tool: 'orderdesk-api-target___post_orders_refunds',
          input: { amount: 12 },
          result: [{ text: '{"error":"An internal error occurred. Please retry later."}' }],
        },
      ],
      conversationId: 's1',
    });
    const { container } = renderChat();
    await userEvent.type(screen.getByLabelText('Message'), 'refund order 10473');
    await userEvent.click(screen.getByRole('button', { name: /send/i }));

    await screen.findByText(/refused the refund/i);
    // The trace row for the failed tool call carries the distinct error styling.
    expect(container.querySelector('.tool.tool-error')).not.toBeNull();
    expect(screen.getByText(/post_orders_refunds — error/i)).toBeInTheDocument();
  });

  it('renders a failed request as a distinct error turn', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response('nope', { status: 502 })),
    );
    renderChat();
    await userEvent.type(screen.getByLabelText('Message'), 'hi');
    await userEvent.click(screen.getByRole('button', { name: /send/i }));
    // A bare 502 may be a function that died after recording the turn: the unknown-outcome copy.
    expect(await screen.findByText(/may already have acted/i)).toBeInTheDocument();
  });
});
