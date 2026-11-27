// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * Runtime configuration, fetched from `/config.json` at startup (never baked into the bundle), so one
 * build runs in any environment. LegacyFrontendStack writes public identity values and the
 * same-origin `/api` prefix. Its CloudFront behavior strips that prefix and forwards through the
 * legacy application's CloudFront VPC origin. `public/config.json` is the local-development default.
 * The console never receives agent configuration.
 */
export interface ConsoleConfig {
  /** The SPA app client both frontends share (authorization code + PKCE, no secret). */
  clientId: string;
  /** The Cognito domain, e.g. https://orderdesk-111122223333.auth.us-west-2.amazoncognito.com */
  cognitoDomain: string;
  /** Same-origin CloudFront behavior prefix for the legacy application. */
  legacyApplicationUrl: string;
}

const REQUIRED = ['clientId', 'cognitoDomain', 'legacyApplicationUrl'] as const;

export async function loadConfig(): Promise<ConsoleConfig> {
  const resp = await fetch('/config.json', { cache: 'no-store' });
  if (!resp.ok) {
    throw new Error(`Failed to load /config.json (HTTP ${resp.status})`);
  }
  const raw = ((await resp.json()) ?? {}) as Record<string, unknown>;
  const missing = REQUIRED.filter((key) => typeof raw[key] !== 'string' || raw[key] === '');
  if (missing.length > 0) {
    throw new Error(`config.json is missing: ${missing.join(', ')}`);
  }
  return {
    clientId: raw.clientId as string,
    // Normalised so endpoint paths never contain doubled slashes.
    cognitoDomain: (raw.cognitoDomain as string).replace(/\/+$/, ''),
    legacyApplicationUrl: (raw.legacyApplicationUrl as string).replace(/\/+$/, ''),
  };
}
