// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { authorizeUrl, codeChallenge, completeSignIn, SESSION_KEYS, signOut } from './auth';
import type { ConsoleConfig } from './config';

const cfg: ConsoleConfig = {
  clientId: 'client123',
  cognitoDomain: 'https://orderdesk-1.auth.us-west-2.amazoncognito.com',
  legacyApplicationUrl: '/api',
};
const REDIRECT = `${window.location.origin}/`;
const USER = '68819350-6081-4c3a-9d1e-2f0b7a6c5d4e';

/** A token-shaped string with these claims. The console only reads them for display. */
function jwt(claims: Record<string, unknown>): string {
  const part = (o: unknown) =>
    btoa(JSON.stringify(o)).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  return `${part({ alg: 'RS256' })}.${part(claims)}.signature`;
}

beforeEach(() => {
  sessionStorage.clear();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('authorizeUrl', () => {
  it('asks Cognito for a code with PKCE S256, a state, and the openid email profile scope', async () => {
    const url = new URL(await authorizeUrl(cfg));
    expect(`${url.origin}${url.pathname}`).toBe(`${cfg.cognitoDomain}/oauth2/authorize`);
    const q = url.searchParams;
    expect(q.get('response_type')).toBe('code');
    expect(q.get('client_id')).toBe('client123');
    expect(q.get('redirect_uri')).toBe(REDIRECT);
    expect(q.get('scope')).toBe('openid email profile');
    expect(url.search).toContain('scope=openid%20email%20profile');
    expect(q.get('code_challenge_method')).toBe('S256');

    // The state and the verifier are kept for the callback; the challenge is S256 of that verifier.
    const state = sessionStorage.getItem(SESSION_KEYS.state);
    const verifier = sessionStorage.getItem(SESSION_KEYS.verifier);
    expect(state).toMatch(/^[\w-]{16}$/);
    expect(verifier).toMatch(/^[\w-]{64}$/);
    expect(q.get('state')).toBe(state);
    expect(q.get('code_challenge')).toBe(await codeChallenge(String(verifier)));
  });

  it('mints a new verifier and state every time', async () => {
    const first = new URL(await authorizeUrl(cfg)).searchParams;
    const second = new URL(await authorizeUrl(cfg)).searchParams;
    expect(second.get('state')).not.toBe(first.get('state'));
    expect(second.get('code_challenge')).not.toBe(first.get('code_challenge'));
  });
});

describe('codeChallenge', () => {
  it('is base64url(SHA-256(verifier)): the example in RFC 7636, appendix B', async () => {
    // The RFC's published example values, not credentials.
    const verifier = 'dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk'; // pragma: allowlist secret
    const challenge = 'E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM'; // pragma: allowlist secret
    await expect(codeChallenge(verifier)).resolves.toBe(challenge);
  });
});

describe('completeSignIn', () => {
  it('swaps the code and its verifier at the token endpoint, and keeps the token and username', async () => {
    sessionStorage.setItem(SESSION_KEYS.state, 'st8');
    sessionStorage.setItem(SESSION_KEYS.verifier, 'v3rifier');
    const token = jwt({ username: USER, 'cognito:groups': ['refund'] });
    const fetchMock = vi.fn(
      async () => new Response(JSON.stringify({ access_token: token, token_type: 'Bearer' })),
    );
    vi.stubGlobal('fetch', fetchMock);

    await completeSignIn(cfg, 'the-code', 'st8');

    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe(`${cfg.cognitoDomain}/oauth2/token`);
    expect(init.method).toBe('POST');
    expect(init.headers).toEqual({ 'content-type': 'application/x-www-form-urlencoded' });
    expect(Object.fromEntries(new URLSearchParams(String(init.body)))).toEqual({
      grant_type: 'authorization_code',
      client_id: 'client123',
      code: 'the-code',
      redirect_uri: REDIRECT,
      code_verifier: 'v3rifier',
    });
    expect(sessionStorage.getItem(SESSION_KEYS.accessToken)).toBe(token);
    expect(sessionStorage.getItem(SESSION_KEYS.user)).toBe(USER);
    expect(sessionStorage.getItem(SESSION_KEYS.verifier)).toBeNull();
    expect(sessionStorage.getItem(SESSION_KEYS.state)).toBeNull();
  });

  it('refuses a callback whose state does not match, before any exchange', async () => {
    sessionStorage.setItem(SESSION_KEYS.state, 'st8');
    const fetchMock = vi.fn();
    vi.stubGlobal('fetch', fetchMock);
    await expect(completeSignIn(cfg, 'c', 'forged')).rejects.toThrow(
      'State mismatch — please sign in again.',
    );
    await expect(completeSignIn(cfg, 'c', null)).rejects.toThrow('State mismatch');
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('reports a refused exchange with its HTTP status', async () => {
    sessionStorage.setItem(SESSION_KEYS.state, 'st8');
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response('{"error":"invalid_grant"}', { status: 400 })),
    );
    await expect(completeSignIn(cfg, 'c', 'st8')).rejects.toThrow(
      'Token exchange failed (HTTP 400)',
    );
    expect(sessionStorage.getItem(SESSION_KEYS.accessToken)).toBeNull();
  });
});

describe('signOut', () => {
  it("forgets the console's token and returns Cognito's logout URL for this origin", () => {
    sessionStorage.setItem(SESSION_KEYS.accessToken, 'AT');
    sessionStorage.setItem(SESSION_KEYS.user, USER);
    expect(signOut(cfg)).toBe(
      `${cfg.cognitoDomain}/logout?client_id=client123&logout_uri=${encodeURIComponent(REDIRECT)}`,
    );
    expect(sessionStorage.getItem(SESSION_KEYS.accessToken)).toBeNull();
    expect(sessionStorage.getItem(SESSION_KEYS.user)).toBeNull();
  });
});
