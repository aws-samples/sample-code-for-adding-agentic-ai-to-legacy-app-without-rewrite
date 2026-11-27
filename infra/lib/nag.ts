// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import * as cdk from 'aws-cdk-lib';
import { AwsSolutionsChecks, NagSuppressions } from 'cdk-nag';
import type { BuiltApp } from './build-app';

/**
 * Run cdk-nag's AWS Solutions rules over the app, as part of every synth — `cdk deploy` included.
 *
 * It gates: an unsuppressed rule violation is an error annotation, and the CDK CLI refuses to synth
 * (and so to deploy) an app with one. Every suppression below carries its reason, so the list reads as
 * the demo's security trade-offs rather than as noise that was switched off.
 */
export function applyCdkNag(app: cdk.App, built: BuiltApp): void {
  // `verbose` puts each rule's explanation into the annotation, so a finding reads on its own.
  cdk.Aspects.of(app).add(new AwsSolutionsChecks({ verbose: true }));
  suppressFrameworkOwned(built);
  suppressSupportedPythonRuntime(built);
  suppressAnswerSocketDisconnect(built);
  suppressReviewedIam(built);
  suppressDemoScope(built);
}

function stacksOf(built: BuiltApp): cdk.Stack[] {
  return [
    built.network,
    built.data,
    built.auth,
    built.legacyApp,
    built.agentcore,
    built.assistFrontend,
    built.legacyFrontend,
  ];
}

/**
 * Resources `aws-cdk-lib` synthesizes on our behalf, whose policies and runtimes this repo cannot
 * influence without forking the construct. Matched by construct path rather than a literal path,
 * because two of these paths embed a generated hash that changes across CDK upgrades.
 */
function suppressFrameworkOwned(built: BuiltApp): void {
  const rules: { pattern: RegExp; reason: string }[] = [
    {
      // The custom-resource Provider framework (aws-cdk-lib/custom-resources).
      pattern: /\/framework-on[A-Za-z]+/,
      reason:
        'Synthesized by the aws-cdk-lib custom-resource Provider framework: its managed policy, the lambda:InvokeFunction wildcard on the handler version and its runtime are chosen by the library. The handler it fronts is our own Lambda and is scanned separately.',
    },
    {
      // aws-s3-deployment's bundled uploader Lambda.
      pattern: /\/Custom::CDKBucketDeployment/,
      reason:
        'The uploader Lambda of aws-cdk-lib/aws-s3-deployment (BucketDeployment): its role, the s3 object wildcards it needs to sync the site and its runtime are owned by the library.',
    },
    {
      // The AwsCustomResource singleton, used only to look up CloudFront's origin prefix list.
      pattern: /\/AWS679f53fac002430cb0da5b7982bd2287|\/CustomResourcePolicy/,
      reason:
        'An aws-cdk-lib AwsCustomResource used for the CloudFront origin prefix-list lookup: CDK generates the handler and policy; ec2:DescribeManagedPrefixLists is read-only and has no resource-level ARN.',
    },
  ];
  for (const stack of stacksOf(built)) {
    for (const node of stack.node.findAll()) {
      for (const rule of rules) {
        if (!rule.pattern.test(node.node.path)) continue;
        NagSuppressions.addResourceSuppressions(
          node,
          ['AwsSolutions-IAM4', 'AwsSolutions-IAM5', 'AwsSolutions-L1'].map((id) => ({
            id,
            reason: rule.reason,
          })),
          true,
        );
      }
    }
  }
}

/** WebSocket-specific exceptions: auth lives on $connect; access logging needs account state. */
function suppressAnswerSocketDisconnect(built: BuiltApp): void {
  for (const node of built.agentcore.node.findAll()) {
    if (/\/AnswerSocket\/\$disconnect-Route/.test(node.node.path)) {
      NagSuppressions.addResourceSuppressions(node, [
        {
          id: 'AwsSolutions-APIG4',
          reason:
            'A WebSocket API takes an authorizer on $connect only. $disconnect is called by API Gateway itself when an authorized connection closes, and only deletes that connection record.',
        },
      ]);
    }
    if (/\/AnswerSocketStage(?:\/Resource)?$/.test(node.node.path)) {
      NagSuppressions.addResourceSuppressions(node, [
        {
          id: 'AwsSolutions-APIG1',
          reason:
            'WebSocket access logging requires an account-wide API Gateway CloudWatch role. This disposable demo does not overwrite that shared setting; it keeps Lambda handler logs, detailed stage metrics, throttles and the TTL connections table without logging the token-bearing subprotocol.',
        },
      ]);
    }
  }
}

/** One reviewed IAM finding: where it is, the rule, the exact findings accepted there, and why. */
interface ReviewedIam {
  path: string;
  id: 'AwsSolutions-IAM4' | 'AwsSolutions-IAM5';
  findings: string[];
  reason: string;
}

const BASIC_EXECUTION =
  'Policy::arn:<AWS::Partition>:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole';

/** The Lambdas whose role is CDK's default: AWSLambdaBasicExecutionRole, CloudWatch Logs writes only. */
const BASIC_EXECUTION_ROLES = [
  'orderdesk-agentcore/GatewayInterceptorFn/ServiceRole/Resource',
  'orderdesk-agentcore/MemoryProvisionerFn/ServiceRole/Resource',
  'orderdesk-agentcore/AnswerSocketAuthFn/ServiceRole/Resource',
  'orderdesk-agentcore/AnswerSocketFn/ServiceRole/Resource',
  'orderdesk-agentcore/InvokeWorkerFn/ServiceRole/Resource',
  'orderdesk-agentcore/InvokeApiFn/ServiceRole/Resource',
  'orderdesk-assist-frontend/CognitoCallbackFn/ServiceRole/Resource',
  'orderdesk-legacy-frontend/CognitoCallbackFn/ServiceRole/Resource',
  'orderdesk-auth/UserSeederFn/ServiceRole/Resource',
];

/** Keep authored functions on the latest generally available Lambda Python runtime. */
function suppressSupportedPythonRuntime(built: BuiltApp): void {
  const stacks = new Map(stacksOf(built).map((stack) => [stack.node.id, stack]));
  for (const rolePath of BASIC_EXECUTION_ROLES) {
    const functionPath = rolePath.replace('/ServiceRole', '');
    const stack = stacks.get(functionPath.split('/')[0]);
    if (!stack) throw new Error(`Python runtime entry for an unknown stack: ${functionPath}`);
    NagSuppressions.addResourceSuppressionsByPath(stack, `/${functionPath}`, [
      {
        id: 'AwsSolutions-L1',
        reason:
          'Python 3.14 is the latest generally available Lambda Python runtime. The numerically newer runtime is public preview without the Lambda SLA or Technical Support and is not recommended for production workloads.',
      },
    ]);
  }
}

/**
 * Every IAM wildcard and managed policy in the app, accepted where it is and nowhere else. A finding
 * id carries the exact resource pattern, so a NEW wildcard, a new managed policy, or an accepted one
 * showing up on another resource is a new finding and fails the synth. `{region}` stands for the
 * deploy Region and `{account}` for the account, which a synth renders as `<AWS::AccountId>` when no
 * account is known (the unit tests) and as the account id when it is (`cdk deploy`); everything else
 * is matched literally. A path that no longer exists fails the synth too (cdk-nag refuses a
 * suppression that matches nothing), so this list cannot quietly go stale.
 */
const REVIEWED_IAM: ReviewedIam[] = [
  ...BASIC_EXECUTION_ROLES.map((path) => ({
    path,
    id: 'AwsSolutions-IAM4' as const,
    findings: [BASIC_EXECUTION],
    reason: 'The CDK default Lambda role policy: CloudWatch Logs writes for this function only.',
  })),
  {
    path: 'orderdesk-agentcore/GatewayRole/DefaultPolicy/Resource',
    id: 'AwsSolutions-IAM5',
    findings: ['Resource::<GatewayInterceptorFn1B345D5B.Arn>:*'],
    reason:
      'lambda:InvokeFunction on the interceptor, including its version qualifiers (grantInvoke).',
  },
  {
    path: 'orderdesk-agentcore/AgentRuntimeRole/DefaultPolicy/Resource',
    id: 'AwsSolutions-IAM5',
    findings: [
      'Resource::arn:aws:logs:{region}:{account}:log-group:/aws/bedrock-agentcore/*',
      'Resource::arn:aws:logs:{region}:{account}:log-group:/aws/bedrock-agentcore/runtimes/orderdesk_runtime-*',
      'Resource::arn:aws:logs:{region}:{account}:log-group:*',
      'Resource::arn:aws:bedrock:*::foundation-model/*',
      'Resource::arn:aws:bedrock:*:{account}:inference-profile/*',
      'Resource::<Memory.MemoryArn>/*',
    ],
    reason:
      'The Runtime execution role AWS documents: logs for the runtime log groups the service names by runtime id, and DescribeLogGroups on log-group:*; InvokeModel on foundation models and inference profiles (a cross-Region profile resolves to models in several Regions); and the one Memory, with its events and records.',
  },
  {
    path: 'orderdesk-agentcore/RuntimeUnscopedActions/Resource',
    id: 'AwsSolutions-IAM5',
    findings: ['Resource::*'],
    reason:
      'The Runtime role actions that take no resource ARN, kept apart so that nothing else can add a "*" unseen: X-Ray trace writes and sampling reads, cloudwatch:PutMetricData (conditioned on the bedrock-agentcore namespace) and ecr:GetAuthorizationToken.',
  },
  {
    path: 'orderdesk-agentcore/MemoryControlPlane/Resource',
    id: 'AwsSolutions-IAM5',
    findings: ['Resource::*'],
    reason:
      "The Memory provider needs CreateMemory before an ARN exists and GetMemory/DeleteMemory by the returned physical id during update/delete; scoping this policy to the custom resource's eventual ARN would create a dependency cycle.",
  },
  {
    path: 'orderdesk-agentcore/FindAgentRuntime/Resource',
    id: 'AwsSolutions-IAM5',
    findings: ['Resource::*'],
    reason:
      'bedrock-agentcore:ListAgentRuntimes, which takes no resource ARN: the worker and the status route find the Runtime by name. Attached to those two roles only.',
  },
  {
    path: 'orderdesk-agentcore/AnswerSocketFn/ServiceRole/DefaultPolicy/Resource',
    id: 'AwsSolutions-IAM5',
    findings: ['Resource::<AnswerConnections50211792.Arn>/index/*'],
    reason: "The connections table's indexes (grantWriteData), which include its bySub index.",
  },
  {
    path: 'orderdesk-agentcore/InvokeWorkerFn/ServiceRole/DefaultPolicy/Resource',
    id: 'AwsSolutions-IAM5',
    findings: [
      'Resource::arn:aws:bedrock-agentcore:{region}:{account}:runtime/orderdesk_runtime-*',
      'Resource::<AnswerConnections50211792.Arn>/index/*',
      'Resource::arn:<AWS::Partition>:execute-api:{region}:{account}:<AnswerSocketC6115C2C>/live/*/@connections/*',
    ],
    reason:
      'InvokeAgentRuntime on Runtimes named orderdesk_runtime, whose id suffix is generated when the session creates one; a query on the connections table bySub index; and PostToConnection on the answer socket live stage, for any connection id.',
  },
  {
    path: 'orderdesk-agentcore/InvokeApiFn/ServiceRole/DefaultPolicy/Resource',
    id: 'AwsSolutions-IAM5',
    findings: ['Resource::<InvokeWorkerFn04B41113.Arn>:*'],
    reason: 'lambda:InvokeFunction on the worker, including its version qualifiers (grantInvoke).',
  },
  {
    path: 'orderdesk-legacy-app/Service/TaskDef/ExecutionRole/DefaultPolicy/Resource',
    id: 'AwsSolutions-IAM5',
    findings: ['Resource::*'],
    reason:
      'ecr:GetAuthorizationToken, which takes no resource ARN; the ECS task execution role needs it to pull the image.',
  },
];

/** A finding id, or a regex for one whose pattern includes the deploy Region or account. */
function appliesTo(finding: string): string | { regex: string } {
  if (!/\{(region|account)\}/.test(finding)) return finding;
  const literal = (s: string) => s.replace(/[.*+?^${}()|[\]\\/]/g, '\\$&');
  const pattern = finding
    .split(/(\{region\}|\{account\})/)
    .map((part) => {
      if (part === '{region}') return '[a-z0-9-]+';
      if (part === '{account}') return '(?:<AWS::AccountId>|[0-9]{12})';
      return literal(part);
    })
    .join('');
  return { regex: `/^${pattern}$/` };
}

function suppressReviewedIam(built: BuiltApp): void {
  const stacks = new Map(stacksOf(built).map((stack) => [stack.node.id, stack]));
  for (const entry of REVIEWED_IAM) {
    const stack = stacks.get(entry.path.split('/')[0]);
    if (!stack) throw new Error(`reviewed IAM entry for an unknown stack: ${entry.path}`);
    NagSuppressions.addResourceSuppressionsByPath(stack, `/${entry.path}`, [
      { id: entry.id, reason: entry.reason, appliesTo: entry.findings.map(appliesTo) },
    ]);
  }
}

/**
 * Demo-scope acceptances. OrderDesk is deployed for a session, used by two seeded reps and torn down
 * again. These rules ask for production hardening that would add cost or break the demo, and each is
 * a stack-wide choice (no edge logging, no custom domain, no PITR, no MFA...), so each is accepted per
 * stack with its reason. A finding of any rule not listed here fails the synth; IAM findings are never
 * accepted here, only per resource (suppressReviewedIam).
 */
function suppressDemoScope(built: BuiltApp): void {
  const groups: { ids: string[]; reason: string }[] = [
    {
      ids: [
        'AwsSolutions-CFR1',
        'AwsSolutions-CFR2',
        'AwsSolutions-CFR3',
        'AwsSolutions-S1',
        'AwsSolutions-ELB2',
        'AwsSolutions-VPC7',
      ],
      reason:
        'Demo scope: edge protection and infrastructure logging (geo restriction, WAF, CloudFront/S3/ELB access logs and VPC flow logs) are left out. The Assist HTTP API retains attributed metadata-only access logs, metrics and throttles. The answer WebSocket retains handler logs, metrics and throttles; access logging would require changing the account-wide API Gateway CloudWatch role. The remaining controls add per-request cost and log retention to a stack that exists for one session. A production deployment should enable all of them.',
    },
    {
      ids: ['AwsSolutions-CFR4', 'AwsSolutions-CFR5'],
      reason:
        'Demo scope, and not fixable without external DNS: all three distributions use the CloudFront default certificate, which fixes the viewer TLS floor. The legacy API distribution reaches an internal ALB privately through a CloudFront VPC origin; raising the viewer floor or encrypting the private VPC-origin-to-ALB and ALB-to-task hops needs owned hostnames and matching ACM certificates.',
    },
    {
      ids: ['AwsSolutions-DDB3', 'AwsSolutions-RDS10', 'AwsSolutions-SMG4'],
      reason:
        'Demo scope: point-in-time recovery, RDS deletion protection and secret rotation are off. The demo data is seeded and disposable (the DynamoDB tables hold short-lived turn and connection records with a TTL), and deletion protection would break `npm run destroy`.',
    },
    {
      ids: ['AwsSolutions-COG2', 'AwsSolutions-COG8', 'AwsSolutions-RDS6'],
      reason:
        'Demo scope: MFA is off because the demo signs in live as the two seeded reps; the Cognito Plus tier is not needed for a throwaway pool; and the legacy application uses Secrets Manager credentials for Aurora rather than IAM database authentication.',
    },
    {
      ids: ['AwsSolutions-ECS2'],
      reason:
        'Not a secret leak: the legacy application task passes only non-sensitive configuration as environment variables (COGNITO_ISSUER, COGNITO_CLIENT_ID, COGNITO_REGION, DB_NAME). Every credential is injected through the ECS Secrets mechanism from Secrets Manager.',
    },
  ];
  for (const stack of stacksOf(built)) {
    for (const group of groups) {
      NagSuppressions.addStackSuppressions(
        stack,
        group.ids.map((id) => ({ id, reason: group.reason })),
        true,
      );
    }
  }
}
