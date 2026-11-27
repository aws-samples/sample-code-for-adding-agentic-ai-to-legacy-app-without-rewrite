// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * Deliberate latency. The legacy application answers in milliseconds; the console makes every step
 * feel like a slow server postback, so the contrast with one sentence to Assist is felt. Purely
 * cosmetic. The jitter makes the slowness inconsistent, the way aging enterprise apps are.
 */
export const DELAYS = { lookup: 1500, step: 1100, submit: 1900 } as const;

export type Delay = keyof typeof DELAYS;

export function laggy(base: number): number {
  return base + Math.floor(Math.random() * 600);
}

export function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

/** Waits out one "postback". Injected, so the tests decide when a wait is over. */
export type Wait = (delay: Delay) => Promise<void>;

export const postbackWait: Wait = (delay) => sleep(laggy(DELAYS[delay]));

/**
 * One postback: the grey interstitial goes up, the deliberate wait runs, then `work` (the real call),
 * then the interstitial comes down.
 */
export type Postback = <T>(delay: Delay, work: () => Promise<T>) => Promise<T>;
