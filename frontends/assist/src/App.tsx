// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import { useCallback, useEffect, useState, type ReactNode } from 'react';
import { useAuth } from 'react-oidc-context';
import { useConfig } from './config';
import { cognitoLogoutUrl } from './auth/oidc';
import { agentStatus } from './api';
import Chat from './chat/Chat';

function Centered({ children }: { children: ReactNode }) {
  return (
    <div className="centered" role="status">
      {children}
    </div>
  );
}

function Landing({ onSignIn }: { onSignIn: () => void }) {
  return (
    <div className="landing">
      <div className="landing-card">
        <div className="brand brand-lg">
          AnyCompany OrderDesk <span>Assist</span>
        </div>
        <p className="tagline">
          Ask about any order, shipment, or refund — and get it handled in one message.
        </p>
        <button className="primary" onClick={onSignIn}>
          Sign in
        </button>
      </div>
    </div>
  );
}

type AgentState = 'checking' | 'online' | 'offline';

/**
 * Is the agent online? Asked of the Invoke API, which looks for a READY (or UPDATING) Runtime by
 * name, so Assist comes online by itself when the Runtime is created. Asked when the rep signs in, whenever the tab
 * comes back into view, and on "Check again" — never on a timer.
 */
function useAgentState(accessToken: string | undefined): [AgentState, () => void] {
  const cfg = useConfig();
  const [state, setState] = useState<AgentState>('checking');
  const check = useCallback(() => {
    if (!accessToken) return;
    void agentStatus(cfg, accessToken).then((answer) =>
      // A failed check keeps what we knew; only the first one, with nothing known yet, shows the
      // panel, so "Check again" is there.
      setState((known) =>
        answer !== 'unknown' ? answer : known === 'checking' ? 'offline' : known,
      ),
    );
  }, [cfg, accessToken]);
  useEffect(() => {
    check();
    const onVisible = () => {
      if (document.visibilityState === 'visible') check();
    };
    document.addEventListener('visibilitychange', onVisible);
    window.addEventListener('focus', check);
    return () => {
      document.removeEventListener('visibilitychange', onVisible);
      window.removeEventListener('focus', check);
    };
  }, [check]);
  return [state, check];
}

export default function App() {
  const auth = useAuth();
  const cfg = useConfig();
  const [agent, checkAgent] = useAgentState(auth.user?.access_token);

  const signOut = async () => {
    await auth.removeUser();
    window.location.href = cognitoLogoutUrl(cfg);
  };

  if (auth.isLoading) {
    return <Centered>Loading…</Centered>;
  }
  // Check authenticated BEFORE error so a failed background token renewal (automaticSilentRenew)
  // doesn't eject an already-signed-in rep to a full-screen error.
  if (!auth.isAuthenticated) {
    if (auth.error) {
      return (
        <Centered>
          <span>Sign-in error: {auth.error.message}</span>
          <button className="primary" onClick={() => void auth.signinRedirect()}>
            Try again
          </button>
        </Centered>
      );
    }
    return <Landing onSignIn={() => void auth.signinRedirect()} />;
  }

  const profile = auth.user?.profile;
  const who =
    (profile?.email as string | undefined) ??
    (profile?.['cognito:username'] as string | undefined) ??
    'rep';

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">
          AnyCompany OrderDesk <span>Assist</span>
        </div>
        <div className="who">
          <span className="who-name">{who}</span>
          <button className="link" onClick={() => void signOut()}>
            Sign out
          </button>
        </div>
      </header>
      <main className="main main-chat">
        {agent === 'online' ? (
          <Chat />
        ) : agent === 'offline' ? (
          <AgentNotConnected onCheck={checkAgent} />
        ) : (
          <Centered>Connecting to the assistant…</Centered>
        )}
      </main>
    </div>
  );
}

/**
 * Shown while there is no serving agent Runtime — the session's starting point: the shell and
 * sign-in work, and Assist comes online by itself, at its next check, once the Runtime is READY. The legacy console, which never
 * uses the agent, works regardless.
 */
function AgentNotConnected({ onCheck }: { onCheck: () => void }) {
  return (
    <div className="not-connected" role="status">
      <h2>Connect the agent</h2>
      <p>
        The AnyCompany OrderDesk Assist agent isn’t running yet. Assist comes online by itself as
        soon as it is: nothing to redeploy or reconfigure.
      </p>
      <button className="primary" onClick={onCheck}>
        Check again
      </button>
      <p className="muted">In the meantime, the classic console is still available.</p>
    </div>
  );
}
