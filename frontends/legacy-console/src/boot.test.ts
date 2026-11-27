// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { boot } from './boot';
import { SESSION_KEYS } from './auth';

const deployed = {
  region: 'us-west-2',
  userPoolId: 'us-west-2_abc',
  clientId: 'client123',
  cognitoDomain: 'https://orderdesk-1.auth.us-west-2.amazoncognito.com',
  legacyApplicationUrl: 'https://legacy.example.test',
};
const cfg = {
  clientId: deployed.clientId,
  cognitoDomain: deployed.cognitoDomain,
  legacyApplicationUrl: deployed.legacyApplicationUrl,
};
const USER = '68819350-6081-4c3a-9d1e-2f0b7a6c5d4e';
const payload = btoa(JSON.stringify({ username: USER })).replace(/=+$/, '');
const TOKEN = `header.${payload}.signature`;

function stubFetch() {
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    if (url === '/config.json') return new Response(JSON.stringify(deployed));
    if (url === `${deployed.cognitoDomain}/oauth2/token`) {
      return new Response(JSON.stringify({ access_token: TOKEN }));
    }
    return new Response('not found', { status: 404 });
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

beforeEach(() => {
  sessionStorage.clear();
  window.history.replaceState({}, '', '/');
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('boot', () => {
  it('loads the config and, with no token, is signed out', async () => {
    const fetchMock = stubFetch();
    await expect(boot()).resolves.toEqual({ kind: 'signed-out', cfg });
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it('finishes a sign-in from ?code=, strips it from the address bar, and is signed in', async () => {
    const fetchMock = stubFetch();
    sessionStorage.setItem(SESSION_KEYS.state, 'st8');
    sessionStorage.setItem(SESSION_KEYS.verifier, 'v3rifier');
    window.history.replaceState({}, '', '/?code=the-code&state=st8');

    await expect(boot()).resolves.toEqual({ kind: 'signed-in', cfg, user: USER });

    expect(fetchMock.mock.calls.map(([url]) => String(url))).toEqual([
      '/config.json',
      `${deployed.cognitoDomain}/oauth2/token`,
    ]);
    expect(window.location.search).toBe('');
    expect(sessionStorage.getItem(SESSION_KEYS.accessToken)).toBe(TOKEN);
  });

  it('is signed in on a reload, from the token this tab already holds', async () => {
    stubFetch();
    sessionStorage.setItem(SESSION_KEYS.accessToken, TOKEN);
    sessionStorage.setItem(SESSION_KEYS.user, USER);
    await expect(boot()).resolves.toEqual({ kind: 'signed-in', cfg, user: USER });
  });

  it('stops with the reason when the state does not match', async () => {
    stubFetch();
    sessionStorage.setItem(SESSION_KEYS.state, 'st8');
    window.history.replaceState({}, '', '/?code=the-code&state=forged');
    await expect(boot()).resolves.toEqual({
      kind: 'fatal',
      message: 'State mismatch — please sign in again.',
    });
  });
});
