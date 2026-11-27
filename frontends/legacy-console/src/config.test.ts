// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import { afterEach, describe, expect, it, vi } from 'vitest';
import { loadConfig } from './config';

// What LegacyFrontendStack writes (buildSiteConfig): no agent keys at all.
const deployed = {
  region: 'us-west-2',
  userPoolId: 'us-west-2_abc',
  clientId: 'client123',
  cognitoDomain: 'https://orderdesk-1.auth.us-west-2.amazoncognito.com/',
  legacyApplicationUrl: '/api/',
};

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('loadConfig', () => {
  it('fetches /config.json uncached and reads identity plus API endpoints', async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify(deployed), { status: 200 }));
    vi.stubGlobal('fetch', fetchMock);
    await expect(loadConfig()).resolves.toEqual({
      clientId: 'client123',
      cognitoDomain: 'https://orderdesk-1.auth.us-west-2.amazoncognito.com',
      legacyApplicationUrl: '/api',
    });
    expect(fetchMock).toHaveBeenCalledWith('/config.json', { cache: 'no-store' });
  });

  it('throws when /config.json cannot be loaded', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response('nope', { status: 404 })),
    );
    await expect(loadConfig()).rejects.toThrow('Failed to load /config.json (HTTP 404)');
  });

  it('names a missing key', async () => {
    const partial: Record<string, string> = { ...deployed };
    delete partial.clientId;
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response(JSON.stringify(partial), { status: 200 })),
    );
    await expect(loadConfig()).rejects.toThrow('config.json is missing: clientId');
  });
});
