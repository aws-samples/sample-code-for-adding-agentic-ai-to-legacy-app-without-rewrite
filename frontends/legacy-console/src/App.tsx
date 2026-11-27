// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react';
import type { BootResult } from './boot';
import type { ConsoleConfig } from './config';
import { authorizeUrl, signOut } from './auth';
import { postbackWait, type Delay, type Postback, type Wait } from './latency';
import {
  Interstitial,
  Logo,
  MaintenanceBanner,
  NewBadge,
  StatusBar,
  VisitorCounter,
} from './chrome';
import Wizard from './Wizard';

type View = 'home' | 'wizard' | 'search' | 'reports' | 'admin' | 'help';

/** The left nav. Two entries work; the rest are there to look important. */
const NAV: { view: View; label: string; isNew?: boolean }[] = [
  { view: 'home', label: 'Main Menu' },
  { view: 'wizard', label: 'Refund Wizard (5 steps)', isNew: true },
  { view: 'search', label: 'Order Search' },
  { view: 'reports', label: 'Reports' },
  { view: 'admin', label: 'Admin' },
  { view: 'help', label: 'Help' },
];

export interface AppProps {
  boot: BootResult;
  /** One deliberate postback wait. The tests pass one they control. */
  wait?: Wait;
  /** Full-page navigation, for Cognito sign-in and sign-out. The tests pass a spy. */
  navigate?: (url: string) => void;
}

function assign(url: string): void {
  window.location.assign(url);
}

export default function App({ boot, wait = postbackWait, navigate = assign }: AppProps) {
  const [busy, setBusy] = useState(false);
  const [fatal, setFatal] = useState(boot.kind === 'fatal' ? boot.message : '');
  const [view, setView] = useState<View>('home');
  // Bumped on every nav click, so each click remounts its page: a fresh GET, wizard state and all.
  const [visits, setVisits] = useState(0);
  const [motionOff, setMotionOff] = useState(false);

  const postback = useCallback<Postback>(
    async <T,>(delay: Delay, work: () => Promise<T>): Promise<T> => {
      setBusy(true);
      try {
        await wait(delay);
        return await work();
      } finally {
        setBusy(false);
      }
    },
    [wait],
  );

  const open = async (next: View) => {
    await postback('step', () => Promise.resolve());
    setView(next);
    setVisits((n) => n + 1);
  };

  const signIn = (cfg: ConsoleConfig) => {
    authorizeUrl(cfg).then(navigate, (err: unknown) =>
      setFatal(err instanceof Error ? err.message : String(err)),
    );
  };

  const signedIn = boot.kind === 'signed-in';
  const legacyApplicationUrl = boot.kind === 'signed-in' ? boot.cfg.legacyApplicationUrl : '';
  let content: ReactNode;
  if (fatal) {
    content = (
      <p className="error" role="alert">
        Something went wrong: {fatal}
      </p>
    );
  } else if (boot.kind === 'signed-out') {
    content = <SignIn onSignIn={() => signIn(boot.cfg)} />;
  } else if (view === 'wizard') {
    content = <Wizard key={visits} postback={postback} apiBaseUrl={legacyApplicationUrl} />;
  } else {
    content = <InfoPage key={visits} view={view} focus={visits > 0} />;
  }

  return (
    <div className={motionOff ? 'page motion-off' : 'page'}>
      <div className="shell" inert={busy}>
        <header className="titlebar">
          <Logo />
          <h1 className="product">
            AnyCompany OrderDesk <span className="edition">(Classic)</span>
          </h1>
          {boot.kind === 'signed-in' && (
            <div className="who">
              Logged on as <span className="user">{boot.user}</span>{' '}
              <button type="button" onClick={() => navigate(signOut(boot.cfg))}>
                Sign out
              </button>
            </div>
          )}
        </header>
        <MaintenanceBanner paused={motionOff} onToggle={() => setMotionOff((v) => !v)} />
        <table className="layout" role="presentation">
          <tbody>
            <tr>
              <td className="leftnav">
                {signedIn && (
                  <nav aria-label="Main menu">
                    <ul>
                      {NAV.map((item) => (
                        <li key={item.view}>
                          <button
                            type="button"
                            className="navlink"
                            aria-current={view === item.view ? 'page' : undefined}
                            onClick={() => void open(item.view)}
                          >
                            {item.label}
                          </button>
                          {item.isNew && <NewBadge />}
                        </li>
                      ))}
                    </ul>
                  </nav>
                )}
              </td>
              <td className="content">
                <main>{content}</main>
              </td>
            </tr>
          </tbody>
        </table>
        <footer className="footer">
          <p>Best viewed in Internet Explorer 6.0 at 1024x768</p>
          <p>
            You are visitor number <VisitorCounter />
          </p>
          <p>© 2003 AnyCompany, Inc. All rights reserved. For internal use only.</p>
        </footer>
        <StatusBar busy={busy} signedIn={signedIn} />
      </div>
      {busy && <Interstitial />}
    </div>
  );
}

function SignIn({ onSignIn }: { onSignIn: () => void }) {
  return (
    <div className="signin">
      <h2>Sign in</h2>
      <p className="warning">
        WARNING: This is a private computer system. Unauthorized access is prohibited and may be
        monitored.
      </p>
      <p>The AnyCompany OrderDesk classic console requires sign-in.</p>
      <button type="button" onClick={onSignIn}>
        Sign in
      </button>
    </div>
  );
}

/** Every page that is not the wizard: the main menu, and the dead ends. */
function InfoPage({ view, focus }: { view: Exclude<View, 'wizard'>; focus: boolean }) {
  const heading = useRef<HTMLHeadingElement>(null);
  // After a postback, land on the new page's heading, as a reload would.
  useEffect(() => {
    if (focus) heading.current?.focus();
  }, [focus]);

  const title = (text: string) => (
    <h2 ref={heading} tabIndex={-1}>
      {text}
    </h2>
  );
  switch (view) {
    case 'home':
      return (
        <>
          {title('Main Menu')}
          <p>
            Welcome to AnyCompany OrderDesk (Classic). Please select a module from the menu on the
            left.
          </p>
          <table className="kv whatsnew">
            <caption>What&apos;s New</caption>
            <tbody>
              <tr>
                <th scope="row">03/14/2003</th>
                <td>
                  The Refund Wizard (5 steps) replaces the refund form. Read the Refund Policy (Rev.
                  4) before first use.
                </td>
              </tr>
              <tr>
                <th scope="row">02/28/2003</th>
                <td>Order Search now requires the OrderDesk ActiveX control.</td>
              </tr>
            </tbody>
          </table>
        </>
      );
    case 'search':
      return (
        <>
          {title('Order Search')}
          <p className="error">
            This page requires the OrderDesk ActiveX control, which could not be loaded (error
            0x800A01AD). Install it from the software catalogue, then restart Internet Explorer.
          </p>
        </>
      );
    case 'help':
      return (
        <>
          {title('Help')}
          <p className="error">
            Help is currently unavailable. Please call the IT Help Desk on extension 4357 (HELP).
          </p>
        </>
      );
    case 'reports':
    case 'admin':
      return (
        <>
          {title('Access denied (error 0x80070005)')}
          <p className="error">
            You do not have permission to view this page. Contact your system administrator.
          </p>
        </>
      );
  }
}
