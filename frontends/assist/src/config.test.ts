// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import { afterEach, describe, expect, it, vi } from 'vitest';
import { loadConfig } from './config';

const good = {
  region: 'us-west-2',
  userPoolId: 'us-west-2_abc',
  clientId: 'client123',
  cognitoDomain: 'https://d.auth.us-west-2.amazoncognito.com',
  invokeApiUrl: 'https://api.example.com/chat',
  answerWebSocketUrl: 'wss://socket.example.com/live',
};

afterEach(() => {
  vi.restoreAllMocks();
});

describe('loadConfig', () => {
  it('returns parsed config when /config.json is valid', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response(JSON.stringify(good), { status: 200 })),
    );
    await expect(loadConfig()).resolves.toEqual(good);
  });

  it('throws when /config.json answers with an HTTP error (404)', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response('nope', { status: 404 })),
    );
    await expect(loadConfig()).rejects.toThrow(/config\.json \(404\)/);
  });

  it('throws when the fetch itself fails (network error)', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => {
        throw new TypeError('Failed to fetch');
      }),
    );
    await expect(loadConfig()).rejects.toThrow('Failed to fetch');
  });

  it('requires the Invoke API and browser WebSocket URLs (CDK always writes them)', async () => {
    for (const missing of ['invokeApiUrl', 'answerWebSocketUrl'] as const) {
      const partial: Record<string, string> = { ...good };
      delete partial[missing];
      vi.stubGlobal(
        'fetch',
        vi.fn(async () => new Response(JSON.stringify(partial), { status: 200 })),
      );
      await expect(loadConfig()).rejects.toThrow(missing);
    }
  });

  it('throws when a genuinely required key is missing', async () => {
    const partial = {
      region: good.region,
      userPoolId: good.userPoolId,
      // clientId intentionally omitted
      cognitoDomain: good.cognitoDomain,
      invokeApiUrl: good.invokeApiUrl,
      answerWebSocketUrl: good.answerWebSocketUrl,
    };
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response(JSON.stringify(partial), { status: 200 })),
    );
    await expect(loadConfig()).rejects.toThrow(/clientId/);
  });
});
