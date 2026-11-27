// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import * as cdk from 'aws-cdk-lib';
import { Template, Match } from 'aws-cdk-lib/assertions';
import { NetworkStack } from '../lib/network-stack';
import { DataStack } from '../lib/data-stack';
import { AuthStack } from '../lib/auth-stack';
import { LegacyAppStack } from '../lib/legacy-app-stack';
import { AgentCoreStack } from '../lib/agentcore-stack';

const common = { appName: 'orderdesk', env: { account: '111111111111', region: 'us-west-2' } };

function build() {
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
  return new AgentCoreStack(app, 'orderdesk-agentcore', { ...common, auth, legacyApp });
}

type Statement = {
  Sid?: string;
  Effect?: string;
  Action?: string | string[];
  NotAction?: unknown;
  Resource?: unknown;
  Condition?: unknown;
};

describe('AgentCoreStack', () => {
  const template = Template.fromStack(build());

  const statements = (): Statement[] =>
    Object.values(template.findResources('AWS::IAM::Policy')).flatMap(
      (p) => (p.Properties.PolicyDocument.Statement ?? []) as Statement[],
    );
  const actionsOf = (s: Statement): string[] =>
    Array.isArray(s.Action) ? s.Action : s.Action === undefined ? [] : [s.Action];

  /** Find the single Lambda whose Description contains `needle`. */
  const lambdaByDescription = (needle: string) => {
    const fns = Object.values(template.findResources('AWS::Lambda::Function')).filter((r) =>
      String((r.Properties as { Description?: string }).Description ?? '').includes(needle),
    );
    expect(fns).toHaveLength(1);
    return fns[0].Properties as {
      Handler: string;
      Role: { 'Fn::GetAtt': string[] };
      Environment?: { Variables?: Record<string, unknown> };
    };
  };

  /** Every IAM statement attached to the execution role of that Lambda. */
  const statementsFor = (needle: string): Statement[] => {
    const roleId = lambdaByDescription(needle).Role['Fn::GetAtt'][0];
    return Object.values(template.findResources('AWS::IAM::Policy'))
      .filter((p) =>
        ((p.Properties as { Roles?: { Ref?: string }[] }).Roles ?? []).some(
          (r) => r.Ref === roleId,
        ),
      )
      .flatMap((p) => (p.Properties.PolicyDocument.Statement ?? []) as Statement[]);
  };
  const actionsFor = (needle: string) => statementsFor(needle).flatMap(actionsOf);

  /** Logical id of the single resource of `type` whose Description contains `needle`. */
  const idByDescription = (type: string, needle: string): string => {
    const ids = Object.entries(template.findResources(type))
      .filter(([, r]) =>
        String((r.Properties as { Description?: string }).Description ?? '').includes(needle),
      )
      .map(([id]) => id);
    expect(ids).toHaveLength(1);
    return ids[0];
  };

  /**
   * Everything a role is granted: its inline policies and every policy attached to it, plus any
   * managed policy ARNs (whose grants are not in the template to check).
   */
  const grantsOf = (roleId: string) => {
    const role = template.findResources('AWS::IAM::Role')[roleId].Properties as {
      ManagedPolicyArns?: unknown[];
      Policies?: { PolicyDocument: { Statement?: Statement[] } }[];
    };
    const attached = [
      ...Object.values(template.findResources('AWS::IAM::Policy')),
      ...Object.values(template.findResources('AWS::IAM::ManagedPolicy')),
    ].filter((p) =>
      ((p.Properties as { Roles?: { Ref?: string }[] }).Roles ?? []).some((r) => r.Ref === roleId),
    );
    return {
      managedPolicyArns: role.ManagedPolicyArns ?? [],
      statements: [
        ...(role.Policies ?? []).flatMap((p) => p.PolicyDocument.Statement ?? []),
        ...attached.flatMap((p) => (p.Properties.PolicyDocument.Statement ?? []) as Statement[]),
      ],
    };
  };
  const gatewayRole = () => idByDescription('AWS::IAM::Role', 'Gateway execution role');
  const runtimeRole = () => idByDescription('AWS::IAM::Role', 'Runtime execution role');

  /** Does the IAM action pattern (`*` and `?` wildcards, case-insensitive) cover `action`? */
  const covers = (pattern: string, action: string): boolean => {
    const p = pattern.toLowerCase();
    const a = action.toLowerCase();
    const match = (i: number, j: number): boolean => {
      if (i === p.length) return j === a.length;
      if (p[i] === '*') return match(i + 1, j) || (j < a.length && match(i, j + 1));
      return j < a.length && (p[i] === '?' || p[i] === a[j]) && match(i + 1, j + 1);
    };
    return match(0, 0);
  };

  // ---- the session's starting point: what is here, and what is not ----------------------------

  test('builds neither the Gateway nor the Runtime — those are built live', () => {
    // The only custom resource is the Memory: CDK deploys what the session stands on, not what it
    // builds, so there is no Gateway or Runtime provisioner to keep in step with the session.
    const crs = Object.values(template.findResources('AWS::CloudFormation::CustomResource'));
    expect(crs).toHaveLength(1);
    expect(crs[0].Properties).toMatchObject({ MemoryName: 'orderdesk_memory' });
    const actions = statements().flatMap(actionsOf);
    expect(actions).not.toContain('bedrock-agentcore:CreateGateway');
    expect(actions).not.toContain('bedrock-agentcore:CreateAgentRuntime');
    const outputs = Object.keys(template.toJSON().Outputs ?? {});
    expect(outputs).not.toContain('GatewayUrl');
    expect(outputs).not.toContain('AgentRuntimeArn');
  });

  test('outputs everything the live steps and scripts/session/capture_values.sh read', () => {
    for (const name of [
      'InvokeApiUrl',
      'AnswerWebSocketUrl',
      'InvokeWorkerFunctionName',
      'GatewayRoleArn',
      'InterceptorArn',
      'AgentRuntimeRoleArn',
      'AgentImageUri',
      'MemoryId',
      'ObservabilityConsoleUrl',
    ]) {
      template.hasOutput(name, {});
    }
    template.hasOutput('InvokeApiUrl', { Export: { Name: 'orderdesk-invoke-api-url' } });
  });

  // ---- for the Gateway -------------------------------------------------------------------------

  test('the Gateway role may invoke the interceptor and nothing else', () => {
    const interceptor = idByDescription('AWS::Lambda::Function', 'Gateway interceptor');
    const grants = grantsOf(gatewayRole());
    expect(grants.managedPolicyArns).toEqual([]);
    // Exactly one grant: invoke, on the interceptor's ARN and its versions and aliases.
    const interceptorArn = { 'Fn::GetAtt': [interceptor, 'Arn'] };
    expect(grants.statements).toEqual([
      {
        Effect: 'Allow',
        Action: 'lambda:InvokeFunction',
        Resource: [interceptorArn, { 'Fn::Join': ['', [interceptorArn, ':*']] }],
      },
    ]);
  });

  test('both AgentCore roles carry the confused-deputy conditions AgentCore documents', () => {
    const roles = Object.values(template.findResources('AWS::IAM::Role')).filter((r) =>
      JSON.stringify(r.Properties.AssumeRolePolicyDocument).includes(
        'bedrock-agentcore.amazonaws.com',
      ),
    );
    expect(roles).toHaveLength(2); // the Gateway role and the Runtime role
    for (const role of roles) {
      const [stmt] = role.Properties.AssumeRolePolicyDocument.Statement;
      expect(stmt.Condition.StringEquals['aws:SourceAccount']).toBe('111111111111');
      expect(JSON.stringify(stmt.Condition.ArnLike['aws:SourceArn'])).toContain(
        'arn:aws:bedrock-agentcore:us-west-2:111111111111:*',
      );
    }
  });

  // ---- for the Runtime -------------------------------------------------------------------------

  test('the runtime role invokes models on scoped ARNs only', () => {
    const invokeModel = statements().filter((s) => actionsOf(s).includes('bedrock:InvokeModel'));
    expect(invokeModel).toHaveLength(1);
    expect(invokeModel[0].Resource).not.toBe('*');
  });

  test('the runtime role can send the agent traces and metrics, and no more', () => {
    const granted = grantsOf(runtimeRole()).statements;
    // Every X-Ray or CloudWatch grant the role holds, in whichever of its policies it sits.
    const telemetry = granted.filter((s) =>
      actionsOf(s).some((a) => a === '*' || /^(xray|cloudwatch):/i.test(a)),
    );
    expect(telemetry.flatMap(actionsOf).sort()).toEqual([
      'cloudwatch:PutMetricData',
      'xray:GetSamplingRules',
      'xray:GetSamplingTargets',
      'xray:PutTelemetryRecords',
      'xray:PutTraceSegments',
    ]);
    // The metrics are pinned to AgentCore's namespace, on every statement that grants them.
    for (const s of telemetry.filter((t) => actionsOf(t).includes('cloudwatch:PutMetricData'))) {
      expect(s.Condition).toEqual({
        StringEquals: { 'cloudwatch:namespace': 'bedrock-agentcore' },
      });
    }
    // Spans are delivered into this agent's own log groups, and nowhere else.
    expect(granted.filter((s) => actionsOf(s).includes('logs:PutResourcePolicy'))).toEqual([
      {
        Sid: 'RuntimeSpanDestination',
        Effect: 'Allow',
        Action: 'logs:PutResourcePolicy',
        Resource:
          'arn:aws:logs:us-west-2:111111111111:log-group:/aws/bedrock-agentcore/runtimes/orderdesk_runtime-*',
      },
    ]);
  });

  test('the agent role can invoke no other Runtime', () => {
    const grants = grantsOf(runtimeRole());
    // What a managed policy, or an Allow with NotAction, grants cannot be ruled out from here.
    expect(grants.managedPolicyArns).toEqual([]);
    const allows = grants.statements.filter((s) => s.Effect !== 'Deny');
    expect(allows.filter((s) => s.NotAction !== undefined)).toEqual([]);
    // No action reaches InvokeAgentRuntime (or a variant of it), wildcards included.
    const invokes = allows.filter((s) =>
      actionsOf(s).some(
        (a) =>
          covers(a, 'bedrock-agentcore:InvokeAgentRuntime') ||
          /^bedrock-agentcore:InvokeAgentRuntime/i.test(a),
      ),
    );
    expect(invokes).toEqual([]);
  });

  // ---- Memory ----------------------------------------------------------------------------------

  test('creates the Memory with a semantic long-term namespace per rep', () => {
    template.hasResourceProperties('AWS::CloudFormation::CustomResource', {
      MemoryName: 'orderdesk_memory',
      Namespace: 'support/{actorId}/',
      SemanticStrategyName: 'support_semantic',
      EventExpiryDays: '30',
    });
  });

  test('the runtime role reaches this Memory only, never "*" or a name prefix', () => {
    const memory = statements().find((s) => s.Sid === 'MemoryDataPlane');
    expect(memory).toBeDefined();
    expect(JSON.stringify(memory?.Resource)).toContain('MemoryArn');
    expect(JSON.stringify(memory?.Resource)).not.toContain('orderdesk_memory-*');
  });

  test('no Memory execution role: a built-in strategy needs none', () => {
    const roles = Object.keys(template.findResources('AWS::IAM::Role'));
    expect(roles.some((id) => id.startsWith('MemoryRole'))).toBe(false);
  });

  // ---- Invoke API ------------------------------------------------------------------------------

  test('POST /chat, GET /chat and GET /chat/{turnId}, all behind the JWT authorizer', () => {
    template.hasResourceProperties('AWS::ApiGatewayV2::Authorizer', {
      AuthorizerType: 'JWT',
      IdentitySource: Match.arrayWith(['$request.header.Authorization']),
    });
    const httpRoutes = Object.values(template.findResources('AWS::ApiGatewayV2::Route'))
      .map(
        (r) =>
          r.Properties as {
            RouteKey: string;
            AuthorizerId?: unknown;
            AuthorizationScopes?: string[];
          },
      )
      .filter((r) => !r.RouteKey.startsWith('$'));
    expect(httpRoutes.map((r) => r.RouteKey).sort()).toEqual([
      'GET /chat',
      'GET /chat/{turnId}',
      'POST /chat',
    ]);
    for (const r of httpRoutes) {
      expect(r.AuthorizerId).toBeDefined();
      // An access token's scope, so an ID token (which names the same client) is refused.
      expect(r.AuthorizationScopes).toEqual(['openid', 'aws.cognito.signin.user.admin']);
    }
  });

  test('preserves deployed logical IDs for the variable route and default stage', () => {
    const resources = template.toJSON().Resources as Record<
      string,
      { Type: string; Properties?: Record<string, unknown> }
    >;
    expect(resources.InvokeApiGETchatjobIdF1D49D30).toMatchObject({
      Type: 'AWS::ApiGatewayV2::Route',
      Properties: { RouteKey: 'GET /chat/{turnId}' },
    });
    expect(resources.InvokeApiDefaultStage21E3BC03).toMatchObject({
      Type: 'AWS::ApiGatewayV2::Stage',
      Properties: { StageName: '$default' },
    });
  });

  test('the browser may send an Idempotency-Key', () => {
    template.hasResourceProperties('AWS::ApiGatewayV2::Api', {
      ProtocolType: 'HTTP',
      CorsConfiguration: Match.objectLike({
        AllowHeaders: Match.arrayWith(['idempotency-key']),
      }),
    });
  });

  test('API stages publish detailed metrics and enforce aggregate throttles', () => {
    const stages = Object.values(template.findResources('AWS::ApiGatewayV2::Stage'));
    expect(stages).toHaveLength(2);
    for (const stage of stages) {
      expect(stage.Properties?.DefaultRouteSettings).toEqual({
        DetailedMetricsEnabled: true,
        ThrottlingBurstLimit: 40,
        ThrottlingRateLimit: 20,
      });
    }
  });

  test('the Invoke HTTP API keeps attributed metadata-only access logs', () => {
    const stages = Object.values(template.findResources('AWS::ApiGatewayV2::Stage'));
    const invokeStage = stages.find((stage) => stage.Properties?.StageName === '$default');
    const format = String(invokeStage?.Properties?.AccessLogSettings?.Format);
    expect(invokeStage?.Properties?.AccessLogSettings?.DestinationArn).toBeDefined();
    expect(format).toContain('requestId');
    expect(format).toContain('repSubjectId');
    expect(format).not.toMatch(/authorization|requestBody|responseBody/i);

    const socketStage = stages.find((stage) => stage.Properties?.StageName === 'live');
    expect(socketStage?.Properties?.AccessLogSettings).toBeUndefined();
  });

  test('the turn runs on an async worker, with retries OFF', () => {
    const worker = lambdaByDescription('Invoke API worker');
    expect(worker.Handler).toBe('index.worker');
    // maxEventAge matches the turn deadline in index.py: a queued turn whose caller has already been
    // told it failed must not start.
    template.hasResourceProperties('AWS::Lambda::EventInvokeConfig', {
      MaximumRetryAttempts: 0,
      MaximumEventAgeInSeconds: 90,
    });
  });

  test('the worker finds the Runtime by name, and may invoke only a Runtime by that name', () => {
    const worker = lambdaByDescription('Invoke API worker');
    expect(worker.Environment?.Variables?.AGENT_RUNTIME_NAME).toBe('orderdesk_runtime');
    const invoke = statementsFor('Invoke API worker').find((s) =>
      actionsOf(s).includes('bedrock-agentcore:InvokeAgentRuntime'),
    );
    expect(JSON.stringify(invoke?.Resource)).toContain(':runtime/orderdesk_runtime-*');
    expect(actionsFor('Invoke API worker')).toContain('bedrock-agentcore:ListAgentRuntimes');
  });

  test('only the worker may invoke the runtime — the internet-facing handler may not', () => {
    expect(actionsFor('Invoke API worker')).toContain('bedrock-agentcore:InvokeAgentRuntime');
    // The front door records a turn and hands it off; it only looks the Runtime up for the status.
    expect(actionsFor('Invoke API handler')).not.toContain('bedrock-agentcore:InvokeAgentRuntime');
    expect(actionsFor('Invoke API handler')).toContain('bedrock-agentcore:ListAgentRuntimes');
  });

  test('InvokeAgentRuntime is always resource-scoped, never "*"', () => {
    const invokes = statements().filter((s) =>
      actionsOf(s).includes('bedrock-agentcore:InvokeAgentRuntime'),
    );
    expect(invokes.length).toBeGreaterThan(0);
    for (const s of invokes) expect(s.Resource).not.toBe('*');
  });

  test('a chat turn record is a handoff, not a system of record: the turns table expires its rows', () => {
    template.hasResourceProperties('AWS::DynamoDB::Table', {
      KeySchema: [{ AttributeName: 'turnId', KeyType: 'HASH' }],
      TimeToLiveSpecification: { AttributeName: 'expiresAt', Enabled: true },
    });
  });

  // ---- the answer channel ----------------------------------------------------------------------

  test('a WebSocket answer channel whose $connect is authorized by the rep token', () => {
    template.hasResourceProperties('AWS::ApiGatewayV2::Api', {
      ProtocolType: 'WEBSOCKET',
    });
    template.hasResourceProperties('AWS::ApiGatewayV2::Authorizer', {
      AuthorizerType: 'REQUEST',
      IdentitySource: ['route.request.header.Sec-WebSocket-Protocol'],
    });
    const connect = Object.values(template.findResources('AWS::ApiGatewayV2::Route')).find(
      (r) => (r.Properties as { RouteKey: string }).RouteKey === '$connect',
    );
    expect((connect?.Properties as { AuthorizationType?: string }).AuthorizationType).toBe(
      'CUSTOM',
    );
    const auth = lambdaByDescription('answer socket authorizer');
    expect(Object.keys(auth.Environment?.Variables ?? {}).sort()).toEqual([
      'COGNITO_CLIENT_ID',
      'COGNITO_ISSUER',
    ]);
  });

  test('open connections expire with the token they opened with, and are found by rep', () => {
    template.hasResourceProperties('AWS::DynamoDB::Table', {
      KeySchema: [{ AttributeName: 'connectionId', KeyType: 'HASH' }],
      TimeToLiveSpecification: { AttributeName: 'expiresAt', Enabled: true },
      GlobalSecondaryIndexes: [
        Match.objectLike({
          IndexName: 'bySub',
          KeySchema: [{ AttributeName: 'sub', KeyType: 'HASH' }],
        }),
      ],
    });
  });

  test('only the worker may push to a connection, and only on this API', () => {
    expect(actionsFor('Invoke API worker')).toContain('execute-api:ManageConnections');
    expect(actionsFor('Invoke API handler')).not.toContain('execute-api:ManageConnections');
    const manage = statements().filter((s) =>
      actionsOf(s).includes('execute-api:ManageConnections'),
    );
    expect(manage).toHaveLength(1);
    expect(manage[0].Resource).not.toBe('*');
    const worker = lambdaByDescription('Invoke API worker');
    expect(worker.Environment?.Variables?.ANSWER_WEBSOCKET_MANAGEMENT_URL).toBeDefined();
    expect(worker.Environment?.Variables?.CONNECTIONS_TABLE).toBeDefined();
  });
});
