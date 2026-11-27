// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import * as cdk from 'aws-cdk-lib';
import { NetworkStack } from '../lib/network-stack';
import { DataStack } from '../lib/data-stack';
import { AuthStack } from '../lib/auth-stack';
import { LegacyAppStack } from '../lib/legacy-app-stack';
import { AgentCoreStack } from '../lib/agentcore-stack';
import { AssistFrontendStack } from '../lib/assist-frontend-stack';
import { LegacyFrontendStack } from '../lib/legacy-frontend-stack';

const common = { appName: 'orderdesk', env: { account: '111111111111', region: 'us-west-2' } };

describe('OrderDesk CDK app scaffold', () => {
  test('all seven stacks synthesize without error', () => {
    const app = new cdk.App();
    const network = new NetworkStack(app, 'orderdesk-network', common);
    const data = new DataStack(app, 'orderdesk-data', { ...common, vpc: network.vpc });
    const auth = new AuthStack(app, 'orderdesk-auth', common);
    const legacyApp = new LegacyAppStack(app, 'orderdesk-legacy-app', {
      ...common,
      vpc: network.vpc,
      database: data,
      auth,
    });
    const agentcore = new AgentCoreStack(app, 'orderdesk-agentcore', {
      ...common,
      auth,
      legacyApp,
    });
    // Two independent static frontend stacks. Each has its own private bucket and distribution; the
    // legacy console depends on legacy app for its same-origin CloudFront API proxy.
    const stacks = [
      network,
      data,
      auth,
      legacyApp,
      agentcore,
      new AssistFrontendStack(app, 'orderdesk-assist-frontend', { ...common, auth, agentcore }),
      new LegacyFrontendStack(app, 'orderdesk-legacy-frontend', { ...common, auth, legacyApp }),
    ];
    const assembly = app.synth();
    for (const stack of stacks) {
      expect(assembly.getStackArtifact(stack.artifactId)).toBeDefined();
    }
    expect(stacks).toHaveLength(7);
  });
});
