// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import { loadConfig, type ConsoleConfig } from './config';
import { accessToken, completeSignIn, redirectUri, signedInUser } from './auth';

export type BootResult =
  | { kind: 'signed-in'; cfg: ConsoleConfig; user: string }
  | { kind: 'signed-out'; cfg: ConsoleConfig }
  | { kind: 'fatal'; message: string };

/**
 * Runs once, before the first render: load the config, finish a sign-in if Cognito has just redirected
 * back with `?code=`, and say who (if anyone) is signed in. Outside React on purpose, because an
 * authorization code can be exchanged only once.
 */
export async function boot(): Promise<BootResult> {
  try {
    const cfg = await loadConfig();
    const params = new URLSearchParams(window.location.search);
    const code = params.get('code');
    if (code) {
      await completeSignIn(cfg, code, params.get('state'));
      window.history.replaceState({}, '', redirectUri()); // strip ?code= from the address bar
    }
    return accessToken()
      ? { kind: 'signed-in', cfg, user: signedInUser() }
      : { kind: 'signed-out', cfg };
  } catch (err) {
    return { kind: 'fatal', message: err instanceof Error ? err.message : String(err) };
  }
}
