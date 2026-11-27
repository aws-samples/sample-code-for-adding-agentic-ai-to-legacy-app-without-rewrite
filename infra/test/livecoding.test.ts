// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import * as fs from 'fs';
import * as os from 'os';
import * as path from 'path';
import * as cdk from 'aws-cdk-lib';
import { buildApp } from '../lib/build-app';

/**
 * The app has one shape: the session's starting point. All seven stacks, with the Gateway and the
 * Runtime left for the session (or scripts/steps/finalize.sh) to build.
 */

function synth(context?: Record<string, string>) {
  const outdir = fs.mkdtempSync(path.join(os.tmpdir(), 'orderdesk-cdk-'));
  const app = new cdk.App({ outdir, context });
  const built = buildApp(app);
  app.synth();
  // the temp dir this test made
  const manifest = JSON.parse(fs.readFileSync(path.join(outdir, 'manifest.json'), 'utf8')) as {
    artifacts: Record<string, { type: string }>;
  };
  const stackIds = Object.entries(manifest.artifacts)
    .filter(([, a]) => a.type === 'aws:cloudformation:stack')
    .map(([id]) => id);
  return { built, stackIds };
}

describe('the OrderDesk app', () => {
  test('deploys the same seven stacks whatever the context says', () => {
    const expected = [
      'orderdesk-network',
      'orderdesk-data',
      'orderdesk-auth',
      'orderdesk-legacy-app',
      'orderdesk-agentcore',
      'orderdesk-assist-frontend',
      'orderdesk-legacy-frontend',
    ];
    expect(synth().stackIds.sort()).toEqual([...expected].sort());
    // The retired mode switches no longer change anything.
    expect(
      synth({ includeAgentCore: 'false', liveCodingScaffold: 'true' }).stackIds.sort(),
    ).toEqual([...expected].sort());
  });

  test('Assist is always wired to the Invoke API and the answer channel', () => {
    // Whether the agent is ONLINE is asked of the Invoke API at load, so config.json never changes
    // when the Runtime is built: there is no "bring Assist online" step.
    const { built } = synth();
    expect(built.assistFrontend.siteConfig).toEqual(
      expect.objectContaining({
        invokeApiUrl: expect.anything(),
        answerWebSocketUrl: expect.anything(),
        userPoolId: expect.anything(),
        clientId: expect.anything(),
        cognitoDomain: expect.anything(),
        region: expect.anything(),
      }),
    );
  });

  test('the assist frontend deploys after the AgentCore stack it reads its URLs from', () => {
    const { built } = synth();
    expect(built.assistFrontend.dependencies).toContain(built.agentcore);
  });
});
