// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import { afterEach, describe, expect, it, vi } from 'vitest';
import { DELAYS, laggy, postbackWait } from './latency';

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe('the deliberate latency', () => {
  it('keeps its base delays: lookup 1.5 s, a step 1.1 s, submit 1.9 s', () => {
    expect(DELAYS).toEqual({ lookup: 1500, step: 1100, submit: 1900 });
  });

  it('adds up to 600 ms of jitter', () => {
    for (let i = 0; i < 50; i++) {
      const ms = laggy(1500);
      expect(ms).toBeGreaterThanOrEqual(1500);
      expect(ms).toBeLessThan(2100);
    }
  });

  it('waits the base delay plus the jitter', async () => {
    vi.useFakeTimers();
    vi.spyOn(Math, 'random').mockReturnValue(0.5); // +300 ms
    let done = false;
    const waiting = postbackWait('lookup').then(() => {
      done = true;
    });
    await vi.advanceTimersByTimeAsync(1799);
    expect(done).toBe(false);
    await vi.advanceTimersByTimeAsync(1);
    await waiting;
    expect(done).toBe(true);
  });
});
