// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import { beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest';
import { act, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

// Mock the auth hook so we can drive App through each state without a live Cognito.
const signinRedirect = vi.fn();
// eslint-disable-next-line @typescript-eslint/no-explicit-any
let mockAuth: any;
vi.mock('react-oidc-context', () => ({
  useAuth: () => mockAuth,
}));

import App from './App';
import { ConfigProvider, type AppConfig } from './config';
import { FakeWebSocket } from './tests/fakeSocket';

const cfg: AppConfig = {
  region: 'us-west-2',
  userPoolId: 'p',
  clientId: 'c',
  cognitoDomain: 'https://d.auth.us-west-2.amazoncognito.com',
  invokeApiUrl: 'https://api.example.com/chat',
  answerWebSocketUrl: 'wss://socket.example.com/live',
};

function renderApp(config: AppConfig = cfg) {
  return render(
    <ConfigProvider value={config}>
      <App />
    </ConfigProvider>,
  );
}

/** The Invoke API's answer to "is the agent online?", in order, one per check. */
function agentStatuses(...answers: string[]) {
  const fetchMock = vi.fn(async () => {
    const agent = answers.length > 1 ? answers.shift() : answers[0];
    return new Response(JSON.stringify({ agent }), { status: 200 });
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

const signedIn = () => ({
  isLoading: false,
  isAuthenticated: true,
  user: { access_token: 'AT', profile: { email: 'mary_major@example.com' } },
  removeUser: vi.fn().mockResolvedValue(undefined),
});

beforeEach(() => {
  signinRedirect.mockReset();
  vi.stubGlobal('WebSocket', FakeWebSocket);
  agentStatuses('online');
});

describe('App auth guard', () => {
  it('shows a loading state while auth initialises', () => {
    mockAuth = { isLoading: true };
    renderApp();
    expect(screen.getByRole('status')).toHaveTextContent(/loading/i);
  });

  it('shows sign-in when unauthenticated and triggers the redirect', async () => {
    mockAuth = { isLoading: false, isAuthenticated: false, signinRedirect };
    renderApp();
    const btn = screen.getByRole('button', { name: /sign in/i });
    await userEvent.click(btn);
    expect(signinRedirect).toHaveBeenCalledTimes(1);
  });

  it('shows the signed-in shell with the user email and a sign-out control', () => {
    mockAuth = {
      isLoading: false,
      isAuthenticated: true,
      user: { profile: { email: 'mary_major@example.com' } },
      removeUser: vi.fn(),
    };
    renderApp();
    expect(screen.getByText('mary_major@example.com')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /sign out/i })).toBeInTheDocument();
  });

  it('shows an error + retry only when unauthenticated', async () => {
    mockAuth = {
      isLoading: false,
      isAuthenticated: false,
      error: new Error('bad state'),
      signinRedirect,
    };
    const { unmount } = renderApp();
    expect(screen.getByRole('status')).toHaveTextContent(/bad state/i);
    await userEvent.click(screen.getByRole('button', { name: /try again/i }));
    expect(signinRedirect).toHaveBeenCalledTimes(1);
    unmount();

    // The same error on a signed-in rep (a failed background renewal) leaves them in the shell.
    mockAuth = {
      isLoading: false,
      isAuthenticated: true,
      error: new Error('bad state'),
      user: { profile: { email: 'mary_major@example.com' } },
      removeUser: vi.fn(),
    };
    renderApp();
    expect(screen.getByText('mary_major@example.com')).toBeInTheDocument();
    expect(screen.queryByText(/bad state/i)).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /try again/i })).not.toBeInTheDocument();
  });

  it('shows the chat once the Invoke API reports the agent online', async () => {
    mockAuth = signedIn();
    const fetchMock = agentStatuses('online');
    renderApp();
    expect(await screen.findByLabelText('Message')).toBeInTheDocument();
    // Asked of the Invoke API with the rep's token: GET on the chat endpoint.
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe(cfg.invokeApiUrl);
    expect((init.headers as Record<string, string>).authorization).toBe('Bearer AT');
  });

  it('shows "connect the agent" while no agent runs, and comes online on "Check again"', async () => {
    mockAuth = signedIn();
    agentStatuses('offline', 'online');
    renderApp();
    expect(await screen.findByRole('heading', { name: /connect the agent/i })).toBeInTheDocument();
    // No composer without an agent behind it.
    expect(screen.queryByLabelText(/message/i)).not.toBeInTheDocument();

    await userEvent.click(screen.getByRole('button', { name: /check again/i }));
    expect(await screen.findByLabelText('Message')).toBeInTheDocument();
  });

  it('checks again when the window regains focus — no timer', async () => {
    mockAuth = signedIn();
    const fetchMock = agentStatuses('offline', 'online');
    renderApp();
    await screen.findByRole('heading', { name: /connect the agent/i });
    expect(fetchMock).toHaveBeenCalledTimes(1);

    window.dispatchEvent(new Event('focus'));
    expect(await screen.findByLabelText('Message')).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it('keeps the chat, and its conversation, when a later check fails', async () => {
    mockAuth = signedIn();
    FakeWebSocket.reset();
    // The agent is online, and a turn's answer is pushed down the socket the chat opened.
    const fetchMock = vi.fn(async (_url: string, init?: RequestInit) => {
      if (init?.method !== 'POST') return new Response(JSON.stringify({ agent: 'online' }));
      setTimeout(
        () =>
          FakeWebSocket.latest().push({
            type: 'turn',
            turnId: 'turn-1',
            status: 'done',
            reply: 'Order 10473 is shipped.',
            toolCalls: [],
            conversationId: 's1',
          }),
        0,
      );
      return new Response(
        JSON.stringify({ turnId: 'turn-1', conversationId: 's1', status: 'pending' }),
        {
          status: 202,
        },
      );
    });
    vi.stubGlobal('fetch', fetchMock);
    const checks = () => fetchMock.mock.calls.filter(([, init]) => init?.method !== 'POST');
    renderApp();
    await userEvent.type(await screen.findByLabelText('Message'), 'status of 10473?');
    await userEvent.click(screen.getByRole('button', { name: /send/i }));
    expect(await screen.findByText(/order 10473 is shipped/i)).toBeInTheDocument();
    expect(checks()).toHaveLength(1);

    fetchMock.mockImplementation(async () => {
      throw new TypeError('network down');
    });
    // act() lets the failed check finish and render before anything is asserted.
    await act(async () => {
      window.dispatchEvent(new Event('focus'));
    });
    expect(checks()).toHaveLength(2);
    expect(screen.getByLabelText('Message')).toBeInTheDocument();
    expect(screen.getByText('status of 10473?')).toBeInTheDocument();
    expect(screen.getByText(/order 10473 is shipped/i)).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: /connect the agent/i })).not.toBeInTheDocument();
  });

  it('shows "connect the agent" when the very first check fails', async () => {
    mockAuth = signedIn();
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response('no', { status: 502 })),
    );
    renderApp();
    expect(await screen.findByRole('heading', { name: /connect the agent/i })).toBeInTheDocument();
  });

  it('sign out clears the user before redirecting', async () => {
    let userCleared = () => {};
    const removeUser = vi.fn(
      () =>
        new Promise<void>((resolve) => {
          userCleared = resolve;
        }),
    );
    mockAuth = {
      isLoading: false,
      isAuthenticated: true,
      user: { profile: { email: 'mary_major@example.com' } },
      removeUser,
    };
    // jsdom cannot navigate, so record where the app sends the browser instead.
    const redirects: string[] = [];
    vi.stubGlobal('location', {
      origin: 'https://assist.example',
      get href() {
        return 'https://assist.example/';
      },
      set href(url: string) {
        redirects.push(url);
      },
    });
    onTestFinished(() => {
      vi.unstubAllGlobals();
    });
    renderApp();
    await userEvent.click(screen.getByRole('button', { name: /sign out/i }));
    expect(removeUser).toHaveBeenCalledTimes(1);
    // Still clearing the user: no redirect yet.
    expect(redirects).toEqual([]);

    userCleared();
    await vi.waitFor(() => expect(redirects).toHaveLength(1));
    expect(redirects[0]).toBe(
      `${cfg.cognitoDomain}/logout?client_id=c&logout_uri=${encodeURIComponent('https://assist.example/')}`,
    );
  });
});
