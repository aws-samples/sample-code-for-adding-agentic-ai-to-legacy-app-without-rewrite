// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import { useEffect, useState } from 'react';

/*
 * The period chrome: a clip-art logo, the scrolling maintenance notice, the blinking NEW! badge, a hit
 * counter, a status bar, and the grey interstitial every postback puts up. All decoration: none of it
 * talks to anything, and every animation stops under prefers-reduced-motion (index.css) or the banner's
 * "Pause animations" button.
 */

/** Clip art, 2003 vintage: a cardboard box, a globe, and a swoosh. Drawn inline, no image files. */
export function Logo() {
  return (
    <svg
      className="logo"
      width="46"
      height="40"
      viewBox="0 0 46 40"
      aria-hidden="true"
      focusable="false"
    >
      <circle cx="31" cy="13" r="11" fill="#3a7bd5" stroke="#0a246a" />
      <ellipse cx="31" cy="13" rx="4.5" ry="11" fill="none" stroke="#bfe0ff" />
      <path d="M20 13h22M22 7h18M22 19h18" fill="none" stroke="#bfe0ff" />
      <path d="M4 19l12-6 12 6-12 6z" fill="#f2c46d" stroke="#6b4a12" />
      <path d="M4 19v13l12 6V25z" fill="#d9a441" stroke="#6b4a12" />
      <path d="M28 19v13l-12 6V25z" fill="#b9822b" stroke="#6b4a12" />
      <path d="M10 16l12 6" stroke="#8b5a1a" strokeWidth="2" />
      <path
        d="M2 36c12 4 30 2 42-12"
        fill="none"
        stroke="#e00000"
        strokeWidth="2.5"
        strokeLinecap="round"
      />
    </svg>
  );
}

function Hourglass() {
  return (
    <svg
      className="hourglass"
      width="28"
      height="36"
      viewBox="0 0 28 36"
      aria-hidden="true"
      focusable="false"
    >
      <rect x="2" y="1" width="24" height="4" fill="#8b5a1a" />
      <rect x="2" y="31" width="24" height="4" fill="#8b5a1a" />
      <path
        d="M5 5h18c0 7-6 10-8 13 2 3 8 6 8 13H5c0-7 6-10 8-13-2-3-8-6-8-13z"
        fill="#eef6ff"
        stroke="#000"
      />
      <path d="M8 8h12c-1 4-4 6-6 8-2-2-5-4-6-8z" fill="#f2c46d" />
      <path d="M8 30c1-3 3-5 6-6 3 1 5 3 6 6z" fill="#f2c46d" />
    </svg>
  );
}

export function MaintenanceBanner({ paused, onToggle }: { paused: boolean; onToggle: () => void }) {
  return (
    <aside className="banner" aria-label="System announcements">
      <div className="marquee">
        <p className="marquee-text">
          *** SCHEDULED MAINTENANCE: ORDERSRV01 will be unavailable Saturday 02:00–06:00 while
          Service Pack 4 is installed. Please save your work and log off before you leave. ***
          Reminder: passwords expire every 30 days. ***
        </p>
      </div>
      <button type="button" className="tiny" aria-pressed={paused} onClick={onToggle}>
        Pause animations
      </button>
    </aside>
  );
}

export function NewBadge() {
  return <span className="new blink">NEW!</span>;
}

export function VisitorCounter() {
  return (
    <span className="counter">
      {'0048213'.split('').map((digit, i) => (
        <span key={i}>{digit}</span>
      ))}
    </span>
  );
}

const SESSION_SECONDS = 20 * 60;

/** Counts down to a timeout that never comes: at zero it starts again. */
function SessionTimer() {
  const [left, setLeft] = useState(SESSION_SECONDS);
  useEffect(() => {
    const id = window.setInterval(() => setLeft((s) => (s <= 1 ? SESSION_SECONDS : s - 1)), 1000);
    return () => window.clearInterval(id);
  }, []);
  const mm = String(Math.floor(left / 60)).padStart(2, '0');
  const ss = String(left % 60).padStart(2, '0');
  return (
    <span role="timer">
      Session expires in {mm}:{ss}
    </span>
  );
}

export function StatusBar({ busy, signedIn }: { busy: boolean; signedIn: boolean }) {
  return (
    <div className="statusbar">
      <span className="cell grow">{busy ? 'Connecting to ORDERSRV01…' : 'Done'}</span>
      {signedIn && (
        <span className="cell">
          <SessionTimer />
        </span>
      )}
      <span className="cell">Local intranet</span>
    </div>
  );
}

/** What every postback looks like: the page greys out behind an hourglass. */
export function Interstitial() {
  return (
    <div className="interstitial">
      <div className="interstitial-box" role="alert">
        <Hourglass />
        <p>Processing your request. Please do not press Back or Refresh.</p>
      </div>
    </div>
  );
}
