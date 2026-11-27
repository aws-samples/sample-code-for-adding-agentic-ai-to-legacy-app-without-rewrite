// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import * as cdk from 'aws-cdk-lib';
import { NetworkStack } from './network-stack';
import { DataStack } from './data-stack';
import { AuthStack } from './auth-stack';
import { LegacyAppStack } from './legacy-app-stack';
import { AgentCoreStack } from './agentcore-stack';
import { AssistFrontendStack } from './assist-frontend-stack';
import { LegacyFrontendStack } from './legacy-frontend-stack';

/** The stacks the OrderDesk app is composed of. */
export interface BuiltApp {
  readonly network: NetworkStack;
  readonly data: DataStack;
  readonly auth: AuthStack;
  readonly legacyApp: LegacyAppStack;
  readonly agentcore: AgentCoreStack;
  /** The modern assist SPA (its own bucket + distribution). */
  readonly assistFrontend: AssistFrontendStack;
  /** The legacy "before" console (its own bucket + distribution + same-origin API proxy). */
  readonly legacyFrontend: LegacyFrontendStack;
}

/**
 * Instantiate the OrderDesk stacks onto `app`: the session's starting point, and nothing more.
 *
 * Dependencies: Data → Network; Legacy app → Network, Data, Auth; AgentCore → Auth; AssistFrontend →
 * Auth, AgentCore; LegacyFrontend → Auth, Legacy app, AssistFrontend (that last: deploy ordering).
 *
 * CDK deploys one thing: everything the live build stands on. The AgentCore Gateway and Runtime are
 * built live in the session (or by `scripts/steps/finalize.sh`, one script per step), not here, so
 * there is no "full" mode to keep in step with the session.
 *
 * The frontend is **two independent stacks** — `orderdesk-assist-frontend` and
 * `orderdesk-legacy-frontend` — each with its own S3 bucket + CloudFront distribution, as in a real
 * modernization (isolated blast radius; the modern app and the legacy app deploy/roll back
 * independently). The assist depends on Auth and AgentCore (for the Invoke API and answer-socket
 * URLs); the legacy console depends on Auth + Legacy application (its distribution proxies `/api`
 * to the legacy application's CloudFront VPC-origin endpoint, and it never uses the agent). Both live
 * at their own distribution **root**.
 *
 * Extracted from `bin/orderdesk.ts` so both the CLI entrypoint and unit tests build the app the same
 * way.
 */
export function buildApp(app: cdk.App): BuiltApp {
  const appName: string = app.node.tryGetContext('appName') ?? 'orderdesk';
  const region: string =
    app.node.tryGetContext('region') ?? process.env.CDK_DEFAULT_REGION ?? 'us-west-2';
  const account: string | undefined = process.env.CDK_DEFAULT_ACCOUNT;

  const env: cdk.Environment = { account, region };
  const stackName = (suffix: string): string => `${appName}-${suffix}`;
  const common = { env, appName };

  const network = new NetworkStack(app, stackName('network'), common);
  const data = new DataStack(app, stackName('data'), { ...common, vpc: network.vpc });
  const auth = new AuthStack(app, stackName('auth'), common);
  const legacyApp = new LegacyAppStack(app, stackName('legacy-app'), {
    ...common,
    vpc: network.vpc,
    database: data,
    auth,
  });
  const agentcore = new AgentCoreStack(app, stackName('agentcore'), {
    ...common,
    auth,
    legacyApp,
  });

  // Two independent frontend stacks. Assist uses the Invoke API; the legacy console keeps its API
  // same-origin through a CloudFront /api behavior to the untouched legacy application.
  const assistFrontend = new AssistFrontendStack(app, stackName('assist-frontend'), {
    ...common,
    auth,
    agentcore,
  });
  assistFrontend.addStackDependency(auth);
  assistFrontend.addStackDependency(agentcore);

  const legacyFrontend = new LegacyFrontendStack(app, stackName('legacy-frontend'), {
    ...common,
    auth,
    legacyApp,
  });
  legacyFrontend.addStackDependency(auth);
  legacyFrontend.addStackDependency(legacyApp);
  // Deploy-ordering only: both frontend stacks register a callback URL on the SAME shared Cognito
  // app client via a read-modify-write custom resource, so we serialize them to avoid a lost-update
  // race under a concurrent `cdk deploy`. This edge does NOT couple their runtime resources
  // (separate buckets/distributions) — a runtime issue in one frontend can't affect the other.
  legacyFrontend.addStackDependency(assistFrontend);

  cdk.Tags.of(app).add('project', appName);
  cdk.Tags.of(app).add('demo', 'orderdesk-codetalk');

  return {
    network,
    data,
    auth,
    legacyApp,
    agentcore,
    assistFrontend,
    legacyFrontend,
  };
}
