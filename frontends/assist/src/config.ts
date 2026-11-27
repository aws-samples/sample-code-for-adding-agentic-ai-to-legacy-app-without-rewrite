// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import { createContext, useContext } from 'react';

/**
 * Runtime configuration, fetched from `/config.json` at startup (not baked into the bundle) so the
 * same build can be deployed to any environment. All values are **public** (no secrets): Cognito
 * ids, the hosted-UI domain, and the Invoke API and answer-socket URLs. AssistFrontendStack injects
 * the real file at deploy; a committed default supports local dev.
 *
 * Nothing here says whether the agent is online: Assist asks the Invoke API (`GET /chat`), so this
 * file never changes when the Runtime is built.
 */
export interface AppConfig {
  region: string;
  userPoolId: string;
  clientId: string;
  /** Full Cognito hosted-UI domain, e.g. https://orderdesk-123.auth.us-west-2.amazoncognito.com */
  cognitoDomain: string;
  /** Invoke API chat endpoint: POST a turn, GET the agent status, GET `/{turnId}` to catch up. */
  invokeApiUrl: string;
  /** Browser WebSocket endpoint (wss://) that receives finished-turn pushes. */
  answerWebSocketUrl: string;
}

export async function loadConfig(): Promise<AppConfig> {
  const resp = await fetch('/config.json', { cache: 'no-store' });
  if (!resp.ok) {
    throw new Error(`Failed to load /config.json (${resp.status})`);
  }
  const cfg = (await resp.json()) as Partial<AppConfig>;
  const required: (keyof AppConfig)[] = [
    'region',
    'userPoolId',
    'clientId',
    'cognitoDomain',
    'invokeApiUrl',
    'answerWebSocketUrl',
  ];
  const missing = required.filter((k) => !cfg[k]);
  if (missing.length > 0) {
    throw new Error(`config.json is missing: ${missing.join(', ')}`);
  }
  // Normalise cognitoDomain so its endpoint templates never double up a trailing "/" if injected.
  const normalised = { ...cfg } as AppConfig;
  normalised.cognitoDomain = normalised.cognitoDomain.replace(/\/+$/, '');
  return normalised;
}

const ConfigContext = createContext<AppConfig | null>(null);
export const ConfigProvider = ConfigContext.Provider;

export function useConfig(): AppConfig {
  const cfg = useContext(ConfigContext);
  if (!cfg) {
    throw new Error('useConfig must be used within a ConfigProvider');
  }
  return cfg;
}
