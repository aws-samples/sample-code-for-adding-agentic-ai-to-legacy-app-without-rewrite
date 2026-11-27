// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import * as fs from 'fs';
import * as os from 'os';
import * as path from 'path';
import * as cdk from 'aws-cdk-lib';
import { Annotations, Match } from 'aws-cdk-lib/assertions';
import { buildApp } from '../lib/build-app';
import { applyCdkNag } from '../lib/nag';

/**
 * cdk-nag runs inside the app (bin/orderdesk.ts), so an unsuppressed AWS Solutions finding fails
 * `cdk synth` and `cdk deploy`. This is the same check, offline: it fails here first.
 *
 * Synthesized the way `cdk deploy` synthesizes it, with an account: the CLI sets CDK_DEFAULT_ACCOUNT,
 * so an ARN the stacks build renders the account id where an account-less synth renders
 * `<AWS::AccountId>`, and a reviewed finding has to match both. The IAM gate test below synthesizes
 * without one.
 */
describe('cdk-nag AWS Solutions rules', () => {
  const previousAccount = process.env.CDK_DEFAULT_ACCOUNT;
  process.env.CDK_DEFAULT_ACCOUNT = '123456789012';
  const app = new cdk.App({ outdir: fs.mkdtempSync(path.join(os.tmpdir(), 'odk-nag-')) });
  const built = buildApp(app);
  applyCdkNag(app, built);
  app.synth();
  if (previousAccount === undefined) delete process.env.CDK_DEFAULT_ACCOUNT;
  else process.env.CDK_DEFAULT_ACCOUNT = previousAccount;

  const stacks = [
    built.network,
    built.data,
    built.auth,
    built.legacyApp,
    built.agentcore,
    built.assistFrontend,
    built.legacyFrontend,
  ];

  test.each(stacks.map((s) => [s.stackName, s] as const))(
    '%s has no unsuppressed error',
    (_name, stack) => {
      const errors = Annotations.fromStack(stack).findError(
        '*',
        Match.stringLikeRegexp('AwsSolutions-.*'),
      );
      expect(errors.map((e) => `${e.id}: ${String(e.entry.data).slice(0, 160)}`)).toEqual([]);
    },
  );
});

describe('the IAM gate', () => {
  test('a new wildcard on a role whose wildcards were reviewed still fails the synth', () => {
    // No account here (CDK_DEFAULT_ACCOUNT is unset under jest), so the reviewed findings that name
    // one are matched in their `<AWS::AccountId>` form: the only error must be the new wildcard.
    const app = new cdk.App({ outdir: fs.mkdtempSync(path.join(os.tmpdir(), 'odk-nag-')) });
    const built = buildApp(app);
    // The worker's role has reviewed wildcards (in their own policies); this one is new.
    const worker = built.agentcore.node.findChild('InvokeWorkerFn') as cdk.aws_lambda.Function;
    worker.addToRolePolicy(
      new cdk.aws_iam.PolicyStatement({ actions: ['s3:GetObject'], resources: ['*'] }),
    );
    applyCdkNag(app, built);
    app.synth();
    const errors = Annotations.fromStack(built.agentcore).findError(
      '*',
      Match.stringLikeRegexp('AwsSolutions-.*'),
    );
    expect(errors.map((e) => `${e.id}: ${String(e.entry.data).slice(0, 60)}`)).toEqual([
      expect.stringMatching(
        /^\/orderdesk-agentcore\/InvokeWorkerFn\/ServiceRole\/DefaultPolicy\/Resource: AwsSolutions-IAM5\[Resource::\*\]/,
      ),
    ]);
  });
});
