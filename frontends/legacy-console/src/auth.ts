// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import type { ConsoleConfig } from './config';

/**
 * Sign-in, by hand: Cognito's authorization-code flow with PKCE (S256) on the app client both frontends
 * share. No client secret and no OIDC library. Everything is kept in this tab's sessionStorage, under
 * these keys.
 */
export const SESSION_KEYS = {
  accessToken: 'od_legacy_at',
  user: 'od_legacy_user',
  verifier: 'od_legacy_verifier',
  state: 'od_legacy_state',
} as const;

/** The console is served at its own root, and that root is its registered callback and logout URL. */
export function redirectUri(): string {
  return `${window.location.origin}/`;
}

function base64url(bytes: Uint8Array): string {
  let binary = '';
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

function randomString(byteLength: number): string {
  return base64url(crypto.getRandomValues(new Uint8Array(byteLength)));
}

/** The S256 code challenge: base64url(SHA-256(verifier)). */
export async function codeChallenge(verifier: string): Promise<string> {
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(verifier));
  return base64url(new Uint8Array(digest));
}

/**
 * Start sign-in: mint a verifier and a state, keep both for the callback, and return Cognito's
 * authorize URL for the caller to navigate to.
 */
export async function authorizeUrl(cfg: ConsoleConfig): Promise<string> {
  const verifier = randomString(48);
  const state = randomString(12);
  sessionStorage.setItem(SESSION_KEYS.verifier, verifier);
  sessionStorage.setItem(SESSION_KEYS.state, state);
  const params: [string, string][] = [
    ['response_type', 'code'],
    ['client_id', cfg.clientId],
    ['redirect_uri', redirectUri()],
    ['scope', 'openid email profile'],
    ['state', state],
    ['code_challenge', await codeChallenge(verifier)],
    ['code_challenge_method', 'S256'],
  ];
  const query = params.map(([k, v]) => `${k}=${encodeURIComponent(v)}`).join('&');
  return `${cfg.cognitoDomain}/oauth2/authorize?${query}`;
}

/** The access token's claims. Only read for display: the legacy application verifies the token. */
function claimsOf(jwt: string): Record<string, unknown> {
  try {
    const payload = jwt.split('.')[1].replace(/-/g, '+').replace(/_/g, '/');
    const binary = atob(payload + '==='.slice((payload.length + 3) % 4));
    const json = new TextDecoder().decode(Uint8Array.from(binary, (c) => c.charCodeAt(0)));
    const claims: unknown = JSON.parse(json);
    return claims && typeof claims === 'object' ? (claims as Record<string, unknown>) : {};
  } catch {
    return {};
  }
}

/** Who is signed in, as the token says: its `username` (a UUID in this pool). */
function usernameOf(accessToken: string): string {
  const claims = claimsOf(accessToken);
  const name = [claims.username, claims['cognito:username'], claims.sub].find(
    (v): v is string => typeof v === 'string' && v !== '',
  );
  return name ?? 'signed in';
}

/**
 * The callback: check the state, swap the code (with its verifier) for tokens at the token endpoint,
 * and keep the access token and the username.
 */
export async function completeSignIn(
  cfg: ConsoleConfig,
  code: string,
  returnedState: string | null,
): Promise<void> {
  const expected = sessionStorage.getItem(SESSION_KEYS.state);
  if (!expected || returnedState !== expected) {
    throw new Error('State mismatch — please sign in again.');
  }
  const body = new URLSearchParams({
    grant_type: 'authorization_code',
    client_id: cfg.clientId,
    code,
    redirect_uri: redirectUri(),
    code_verifier: sessionStorage.getItem(SESSION_KEYS.verifier) ?? '',
  });
  const resp = await fetch(`${cfg.cognitoDomain}/oauth2/token`, {
    method: 'POST',
    headers: { 'content-type': 'application/x-www-form-urlencoded' },
    body: body.toString(),
  });
  if (!resp.ok) {
    throw new Error(`Token exchange failed (HTTP ${resp.status})`);
  }
  const tokens = (await resp.json()) as { access_token?: unknown };
  if (typeof tokens.access_token !== 'string' || tokens.access_token === '') {
    throw new Error('Token exchange failed (no access token)');
  }
  sessionStorage.setItem(SESSION_KEYS.accessToken, tokens.access_token);
  sessionStorage.setItem(SESSION_KEYS.user, usernameOf(tokens.access_token));
  sessionStorage.removeItem(SESSION_KEYS.verifier);
  sessionStorage.removeItem(SESSION_KEYS.state);
}

export function accessToken(): string | null {
  return sessionStorage.getItem(SESSION_KEYS.accessToken);
}

export function signedInUser(): string {
  return sessionStorage.getItem(SESSION_KEYS.user) || 'signed in';
}

/** Forget the console's token and return Cognito's logout URL, which ends the Cognito session too. */
export function signOut(cfg: ConsoleConfig): string {
  sessionStorage.removeItem(SESSION_KEYS.accessToken);
  sessionStorage.removeItem(SESSION_KEYS.user);
  return (
    `${cfg.cognitoDomain}/logout?client_id=${encodeURIComponent(cfg.clientId)}` +
    `&logout_uri=${encodeURIComponent(redirectUri())}`
  );
}
