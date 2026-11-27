// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import * as path from 'path';
import * as cdk from 'aws-cdk-lib';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as lambda from 'aws-cdk-lib/aws-lambda';
import * as logs from 'aws-cdk-lib/aws-logs';
import * as dynamodb from 'aws-cdk-lib/aws-dynamodb';
import { DockerImageAsset, Platform } from 'aws-cdk-lib/aws-ecr-assets';
import { AccessLogField, AccessLogFormat } from 'aws-cdk-lib/aws-apigateway';
import {
  CorsHttpMethod,
  HttpApi,
  HttpMethod,
  LogGroupLogDestination,
  WebSocketApi,
  WebSocketStage,
} from 'aws-cdk-lib/aws-apigatewayv2';
import {
  HttpLambdaIntegration,
  WebSocketLambdaIntegration,
} from 'aws-cdk-lib/aws-apigatewayv2-integrations';
import {
  HttpJwtAuthorizer,
  WebSocketLambdaAuthorizer,
} from 'aws-cdk-lib/aws-apigatewayv2-authorizers';
import { Provider } from 'aws-cdk-lib/custom-resources';
import { Construct } from 'constructs';
import { OrderDeskStackProps } from './common';
import { AuthStack } from './auth-stack';
import { LegacyAppStack } from './legacy-app-stack';
import { bundledPythonCode, PYTHON_ASSET_EXCLUDE } from './bundling';

export interface AgentCoreStackProps extends OrderDeskStackProps {
  readonly auth: AuthStack;
  readonly legacyApp: LegacyAppStack;
}

/**
 * AgentCoreStack — everything the session's AgentCore build stands on, and nothing it builds.
 *
 * CDK deploys the session's STARTING point. The two pieces the session builds — the AgentCore
 * Gateway (with its OpenAPI target and interceptor) and the AgentCore Runtime — are not here: they are
 * built live in the session, and `scripts/steps/finalize.sh` builds them the same way, one script
 * per step, when you want the end state without a session. This stack holds what they need:
 *
 * - the **AgentCore Gateway role** and **one interceptor Lambda** registered at REQUEST and RESPONSE
 *   (unchanged Cognito access-token relay, refund `Idempotency-Key`, contact-field narrowing);
 * - the **OrderDesk agent image** (ECR) and **AgentCore Runtime role**;
 * - **AgentCore Memory**, deployed rather than built because its create is the one multi-minute wait;
 * - the **Assist Invoke API**, an API Gateway HTTP API with Cognito JWT authorizer, handler, and async
 *   worker; and the **Assist answer WebSocket**, an API Gateway WebSocket API the worker pushes through.
 *   The worker finds the Runtime by name, so Assist comes online on its own the moment a Runtime called
 *   `<app>_runtime` is READY — no wiring step.
 */
export class AgentCoreStack extends cdk.Stack {
  /** Assist Invoke API (API Gateway HTTP API): submit/status/catch-up endpoint. */
  public readonly invokeApiUrl: string;
  /** Browser WSS URL for the Assist answer WebSocket (API Gateway WebSocket API). */
  public readonly answerWebSocketUrl: string;

  constructor(scope: Construct, id: string, props: AgentCoreStackProps) {
    super(scope, id, props);
    cdk.Tags.of(this).add('stack', 'agentcore');

    // The fixed names the session and the scripts create the Gateway and the Runtime under. The
    // worker finds the Runtime by this name, and its invoke permission is scoped to it.
    const runtimeName = `${props.appName}_runtime`; // pattern [a-zA-Z][a-zA-Z0-9_]{0,47}: no hyphens
    const runtimeArnPrefix = `arn:aws:bedrock-agentcore:${this.region}:${this.account}:runtime/${runtimeName}-*`;
    // Confused-deputy guard for both service roles, as AgentCore's own trust-policy examples do: the
    // service may assume them only on behalf of a resource in THIS account and region.
    const agentCorePrincipal = new iam.ServicePrincipal('bedrock-agentcore.amazonaws.com', {
      conditions: {
        StringEquals: { 'aws:SourceAccount': this.account },
        ArnLike: { 'aws:SourceArn': `arn:aws:bedrock-agentcore:${this.region}:${this.account}:*` },
      },
    });

    const issuer = `https://cognito-idp.${this.region}.amazonaws.com/${props.auth.userPool.userPoolId}`;
    const clientId = props.auth.userPoolClient.userPoolClientId;

    // ---- For the Gateway (built live) ------------------------------------------------------------

    // Execution role the Gateway assumes. The OpenAPI target calls the legacy application's
    // CloudFront HTTPS endpoint with the rep's own token, so the only AWS permission this role needs
    // is invoking the interceptor.
    const gatewayRole = new iam.Role(this, 'GatewayRole', {
      assumedBy: agentCorePrincipal,
      description: 'OrderDesk AgentCore Gateway execution role',
    });

    // The Gateway's interceptor, on both interception points. REQUEST: relay the rep's validated Cognito
    // access token as the outbound Authorization header, and set the refund's Idempotency-Key. RESPONSE:
    // narrow customer contact fields. Pure stdlib, so a plain asset is enough.
    const interceptorFn = new lambda.Function(this, 'GatewayInterceptorFn', {
      runtime: lambda.Runtime.PYTHON_3_14,
      handler: 'index.lambda_handler',
      code: lambda.Code.fromAsset(
        path.join(__dirname, '..', 'lambdas', 'runtime', 'agentcore_interceptor'),
        { exclude: PYTHON_ASSET_EXCLUDE },
      ),
      timeout: cdk.Duration.seconds(10),
      memorySize: 128,
      logGroup: new logs.LogGroup(this, 'GatewayInterceptorLogs', {
        retention: logs.RetentionDays.ONE_WEEK,
        removalPolicy: cdk.RemovalPolicy.DESTROY,
      }),
      description: 'OrderDesk AgentCore Gateway interceptor (token relay, refund key, redaction)',
    });
    // The Gateway role invokes this function and nothing else.
    interceptorFn.grantInvoke(gatewayRole);

    // ---- For the Runtime (built live) ------------------------------------------------------------

    // The agent image must be arm64 to match the AgentCore Runtime (Graviton); native/fast on Apple
    // Silicon. Built via finch/Docker at deploy (CDK_DOCKER=finch).
    const agentImage = new DockerImageAsset(this, 'AgentImage', {
      directory: path.join(__dirname, '..', '..', 'services', 'agent'),
      platform: Platform.LINUX_ARM64,
    });

    // Execution role the AgentCore Runtime assumes: pull the image, write its logs and traces, and
    // invoke the Bedrock model. (Memory access is granted below, next to the Memory it is scoped to.)
    const runtimeRole = new iam.Role(this, 'AgentRuntimeRole', {
      assumedBy: agentCorePrincipal,
      description: 'OrderDesk AgentCore Runtime execution role',
    });
    // Pull the image: repository-scoped. (ecr:GetAuthorizationToken takes no ARN: see below.)
    runtimeRole.addToPolicy(
      new iam.PolicyStatement({
        sid: 'PullAgentImage',
        actions: [
          'ecr:BatchCheckLayerAvailability',
          'ecr:GetDownloadUrlForLayer',
          'ecr:BatchGetImage',
        ],
        resources: [agentImage.repository.repositoryArn],
      }),
    );
    runtimeRole.addToPolicy(
      new iam.PolicyStatement({
        sid: 'RuntimeLogs',
        actions: [
          'logs:CreateLogGroup',
          'logs:CreateLogStream',
          'logs:PutLogEvents',
          'logs:DescribeLogStreams',
        ],
        resources: [
          `arn:aws:logs:${this.region}:${this.account}:log-group:/aws/bedrock-agentcore/*`,
        ],
      }),
    );
    // Traces and metrics from the agent's own code. The container runs under the AWS Distro for
    // OpenTelemetry (`opentelemetry-instrument`, see services/agent/Dockerfile); these are the
    // statements AgentCore's documented Runtime execution role carries for it. X-Ray's write actions
    // take no resource ARN, and PutMetricData is pinned to the one namespace AgentCore uses.
    // PutResourcePolicy lets AgentCore deliver spans into this agent's own log group.
    //
    // The actions that take no resource ARN live in a policy of their own, so the one reviewed
    // `Resource: "*"` in this role's permissions is exactly these (infra/lib/nag.ts): a "*" added to
    // the role's default policy later is a new finding, and fails the synth.
    new iam.Policy(this, 'RuntimeUnscopedActions', {
      roles: [runtimeRole],
      statements: [
        new iam.PolicyStatement({
          sid: 'RuntimeTraces',
          actions: [
            'xray:PutTraceSegments',
            'xray:PutTelemetryRecords',
            'xray:GetSamplingRules',
            'xray:GetSamplingTargets',
          ],
          resources: ['*'],
        }),
        new iam.PolicyStatement({
          sid: 'RuntimeMetrics',
          actions: ['cloudwatch:PutMetricData'],
          resources: ['*'],
          conditions: { StringEquals: { 'cloudwatch:namespace': 'bedrock-agentcore' } },
        }),
        new iam.PolicyStatement({
          sid: 'ImageRegistryToken',
          actions: ['ecr:GetAuthorizationToken'],
          resources: ['*'],
        }),
      ],
    });
    runtimeRole.addToPolicy(
      new iam.PolicyStatement({
        sid: 'RuntimeSpanDestination',
        actions: ['logs:PutResourcePolicy'],
        resources: [
          `arn:aws:logs:${this.region}:${this.account}:log-group:/aws/bedrock-agentcore/runtimes/${runtimeName}-*`,
        ],
      }),
    );
    runtimeRole.addToPolicy(
      new iam.PolicyStatement({
        sid: 'RuntimeDescribeLogGroups',
        actions: ['logs:DescribeLogGroups'],
        resources: [`arn:aws:logs:${this.region}:${this.account}:log-group:*`],
      }),
    );
    runtimeRole.addToPolicy(
      new iam.PolicyStatement({
        sid: 'InvokeModel',
        actions: ['bedrock:InvokeModel', 'bedrock:InvokeModelWithResponseStream'],
        // Scoped to foundation models + inference profiles; a cross-region inference profile
        // (e.g. us.anthropic.*) resolves to foundation-model ARNs across regions, so both are needed.
        resources: [
          'arn:aws:bedrock:*::foundation-model/*',
          `arn:aws:bedrock:*:${this.account}:inference-profile/*`,
        ],
      }),
    );

    // ---- AgentCore Memory (short-term events + semantic long-term) --------------------------------

    // No Memory execution role, deliberately. A BUILT-IN strategy (plain semanticMemoryStrategy, as
    // below) runs its extraction on the service side and is priced into Memory itself. A role — and
    // bedrock:InvokeModel in this account, billed to this account — is only needed for a built-in
    // strategy WITH OVERRIDES (your own model or prompt) or a self-managed one. Verified: a memory
    // created exactly like this one but with no memoryExecutionRoleArn went ACTIVE and extracted
    // records that retrieve_memories returned.
    const memoryFn = new lambda.Function(this, 'MemoryProvisionerFn', {
      runtime: lambda.Runtime.PYTHON_3_14,
      handler: 'index.on_event',
      code: bundledPythonCode(
        path.join(__dirname, '..', 'lambdas', 'deployment', 'agentcore_memory'),
      ),
      // Memory reaches ACTIVE in a few minutes; allow headroom for semantic-strategy provisioning.
      timeout: cdk.Duration.minutes(15),
      memorySize: 512,
      logGroup: new logs.LogGroup(this, 'MemoryProvisionerLogs', {
        retention: logs.RetentionDays.ONE_WEEK,
        removalPolicy: cdk.RemovalPolicy.DESTROY,
      }),
      description:
        'Creates the OrderDesk AgentCore Memory (short-term events + semantic long-term)',
    });
    // Control-plane memory actions, not scopable to a not-yet-created ARN (justified), in a policy of
    // their own (see RuntimeUnscopedActions). No iam:PassRole: this Memory has no execution role.
    const memoryControlPlane = new iam.Policy(this, 'MemoryControlPlane', {
      roles: [memoryFn.role!],
      statements: [
        new iam.PolicyStatement({
          sid: 'MemoryControlPlane',
          actions: [
            'bedrock-agentcore:CreateMemory',
            'bedrock-agentcore:GetMemory',
            'bedrock-agentcore:DeleteMemory',
          ],
          resources: ['*'],
        }),
      ],
    });

    const memoryProvider = new Provider(this, 'MemoryProvider', {
      onEventHandler: memoryFn,
      logGroup: new logs.LogGroup(this, 'MemoryProviderLogs', {
        retention: logs.RetentionDays.ONE_WEEK,
        removalPolicy: cdk.RemovalPolicy.DESTROY,
      }),
    });

    // Deployed before the session and read back in it (Step 1), not built there: its create is the
    // one multi-minute wait in the build, and the fields that matter are all visible in a readback.
    const memory = new cdk.CustomResource(this, 'Memory', {
      serviceToken: memoryProvider.serviceToken,
      properties: {
        MemoryName: `${props.appName}_memory`, // pattern [a-zA-Z][a-zA-Z0-9_]{0,47}
        SemanticStrategyName: 'support_semantic',
        // Long-term namespace; {actorId} is substituted per event so recall is per rep, and it is the
        // namespace the agent's retrieve_memories reads ("support/<actorId>/"). The trailing slash is
        // AWS's documented recommendation against prefix collisions.
        Namespace: 'support/{actorId}/',
        EventExpiryDays: '30',
        Rev: 'v1',
      },
    });
    // A standalone policy gets no automatic ordering: the provisioner must not run before it is attached.
    memory.node.addDependency(memoryControlPlane);
    const memoryId = memory.getAttString('MemoryId');
    const memoryArn = memory.getAttString('MemoryArn');

    // Memory data-plane ops the agent needs at request time, scoped to this memory and its
    // sub-resources (events/records).
    runtimeRole.addToPolicy(
      new iam.PolicyStatement({
        sid: 'MemoryDataPlane',
        actions: [
          'bedrock-agentcore:CreateEvent',
          'bedrock-agentcore:GetEvent',
          'bedrock-agentcore:ListEvents',
          'bedrock-agentcore:ListSessions',
          'bedrock-agentcore:ListActors',
          'bedrock-agentcore:RetrieveMemoryRecords',
          'bedrock-agentcore:ListMemoryRecords',
          'bedrock-agentcore:GetMemoryRecord',
        ],
        resources: [memoryArn, `${memoryArn}/*`],
      }),
    );

    // ---- Invoke API: accept a turn, run it, push the answer --------------------------------------
    //
    // A turn is accepted by one request and answered down a WebSocket, because an agent turn's lifetime
    // should not be an HTTP request's: its length is the model's to decide, one tool call at a time, and
    // an HTTP API holds a request open for at most 30 s (not raisable). A turn that ran past that would
    // fail the rep's request while it finished behind it, refund included. So POST /chat returns a turn
    // id at once, an async worker runs the turn, and the worker pushes the answer to the rep's open
    // socket. See the module docstring in `lambdas/runtime/invoke_api/index.py`.

    // Turn rows: a handoff between the functions below, keyed by a value derived from the rep and the
    // browser's Idempotency-Key, so a resubmitted Send finds its own turn instead of starting a second
    // turn. They carry a TTL and expire themselves; they never hold a credential.
    const turns = new dynamodb.Table(this, 'ChatTurns', {
      partitionKey: { name: 'turnId', type: dynamodb.AttributeType.STRING },
      billingMode: dynamodb.BillingMode.PAY_PER_REQUEST,
      timeToLiveAttribute: 'expiresAt',
      removalPolicy: cdk.RemovalPolicy.DESTROY,
    });

    // Open answer sockets: which connection belongs to which rep, until the token it opened with
    // expires. The worker looks a rep's connections up by `sub`.
    const connections = new dynamodb.Table(this, 'AnswerConnections', {
      partitionKey: { name: 'connectionId', type: dynamodb.AttributeType.STRING },
      billingMode: dynamodb.BillingMode.PAY_PER_REQUEST,
      timeToLiveAttribute: 'expiresAt',
      removalPolicy: cdk.RemovalPolicy.DESTROY,
    });
    connections.addGlobalSecondaryIndex({
      indexName: 'bySub',
      partitionKey: { name: 'sub', type: dynamodb.AttributeType.STRING },
    });

    // The answer channel. Browsers cannot set headers on a WebSocket, so the SPA offers its access
    // token as a subprotocol (`bearer.<token>`, next to `orderdesk.v1`), which keeps it out of the URL.
    // The authorizer validates it on $connect; the connect handler records the connection and answers
    // with the `orderdesk.v1` subprotocol, which the handshake requires.
    const socketCode = bundledPythonCode(
      path.join(__dirname, '..', 'lambdas', 'runtime', 'answer_socket'),
    );
    const socketAuthFn = new lambda.Function(this, 'AnswerSocketAuthFn', {
      runtime: lambda.Runtime.PYTHON_3_14,
      handler: 'index.authorize',
      code: socketCode,
      timeout: cdk.Duration.seconds(10),
      memorySize: 256,
      environment: { COGNITO_ISSUER: issuer, COGNITO_CLIENT_ID: clientId },
      logGroup: new logs.LogGroup(this, 'AnswerSocketAuthLogs', {
        retention: logs.RetentionDays.ONE_WEEK,
        removalPolicy: cdk.RemovalPolicy.DESTROY,
      }),
      description: 'OrderDesk answer socket authorizer (validates the rep token on $connect)',
    });
    const socketFn = new lambda.Function(this, 'AnswerSocketFn', {
      runtime: lambda.Runtime.PYTHON_3_14,
      handler: 'index.handler',
      code: socketCode,
      timeout: cdk.Duration.seconds(10),
      memorySize: 256,
      environment: { CONNECTIONS_TABLE: connections.tableName },
      logGroup: new logs.LogGroup(this, 'AnswerSocketLogs', {
        retention: logs.RetentionDays.ONE_WEEK,
        removalPolicy: cdk.RemovalPolicy.DESTROY,
      }),
      description: 'OrderDesk answer socket $connect/$disconnect (records open connections)',
    });
    connections.grantWriteData(socketFn);

    const socketApi = new WebSocketApi(this, 'AnswerSocket', {
      description: 'OrderDesk assist answer channel (the worker pushes each finished turn here)',
      connectRouteOptions: {
        integration: new WebSocketLambdaIntegration('AnswerSocketConnect', socketFn),
        authorizer: new WebSocketLambdaAuthorizer('AnswerSocketAuthorizer', socketAuthFn, {
          identitySource: ['route.request.header.Sec-WebSocket-Protocol'],
        }),
      },
      disconnectRouteOptions: {
        integration: new WebSocketLambdaIntegration('AnswerSocketDisconnect', socketFn),
      },
    });
    const socketStage = new WebSocketStage(this, 'AnswerSocketStage', {
      webSocketApi: socketApi,
      stageName: 'live',
      autoDeploy: true,
      detailedMetricsEnabled: true,
      throttle: { rateLimit: 20, burstLimit: 40 },
    });
    // Checkov's API-stage logging rule is accepted only here. WebSocket access logging requires a
    // Region/account-wide API Gateway CloudWatch role; changing that singleton for a disposable demo
    // could disrupt unrelated APIs and leave a dangling role ARN after teardown. Handler logs,
    // detailed metrics and the connections table remain, without ever logging the token subprotocol.
    (socketStage.node.defaultChild as cdk.CfnResource).addMetadata('checkov', {
      skip: [
        {
          id: 'CKV_AWS_95',
          comment:
            'WebSocket access logs require an account-wide API Gateway CloudWatch role; this demo keeps handler logs and metrics without changing shared account settings.',
        },
      ],
    });
    // Browser-facing endpoint: the SPA opens this wss:// URL to receive finished turns.
    this.answerWebSocketUrl = socketStage.url;

    // One code asset backs both functions: the same index.py provides the HTTP `handler` and the
    // async `worker`. Identical asset hash, so this is bundled and uploaded once.
    const invokeApiCode = bundledPythonCode(
      path.join(__dirname, '..', 'lambdas', 'runtime', 'invoke_api'),
    );

    // The worker is the only thing here that talks to the Runtime. It finds it by name on each turn
    // (cached briefly), which is what lets Assist come online by itself when the Runtime is created.
    const invokeWorkerFn = new lambda.Function(this, 'InvokeWorkerFn', {
      runtime: lambda.Runtime.PYTHON_3_14,
      handler: 'index.worker',
      code: invokeApiCode,
      // Bounded, not generous. The handler records a 90 s deadline on each turn and the worker caps its
      // own InvokeAgentRuntime read at 75 s (_TURN_DEADLINE_SECONDS and _AGENT_READ_TIMEOUT_SECONDS in
      // index.py), so anything past ~2 min is a wedged invocation, not a slow turn: stop paying for it.
      timeout: cdk.Duration.minutes(2),
      memorySize: 256,
      environment: {
        AGENT_RUNTIME_NAME: runtimeName,
        TURNS_TABLE: turns.tableName,
        CONNECTIONS_TABLE: connections.tableName,
        ANSWER_WEBSOCKET_MANAGEMENT_URL: socketStage.callbackUrl,
      },
      logGroup: new logs.LogGroup(this, 'InvokeWorkerLogs', {
        retention: logs.RetentionDays.ONE_WEEK,
        removalPolicy: cdk.RemovalPolicy.DESTROY,
      }),
      description: 'OrderDesk Invoke API worker - runs one agent turn and pushes the answer',
    });
    // NO RETRIES of a turn. The refund's Idempotency-Key is derived from the turn (see the interceptor),
    // so a re-run turn repeating the same refund call is answered by the app's dedupe. But a re-run turn
    // is a second model run, and the model may not make the same call twice: a retry is a second
    // decision, not a replay. The worker claims each turn once and writes a terminal status on every
    // exit path. maxEventAge matches the turn deadline: a turn that has waited in the async queue longer
    // than that has already been reported as failed to whoever asked for it.
    invokeWorkerFn.configureAsyncInvoke({
      retryAttempts: 0,
      maxEventAge: cdk.Duration.seconds(90),
    });
    // The worker may invoke only a Runtime by this name (whatever its generated suffix).
    invokeWorkerFn.addToRolePolicy(
      new iam.PolicyStatement({
        sid: 'InvokeAgentRuntime',
        actions: ['bedrock-agentcore:InvokeAgentRuntime'],
        resources: [runtimeArnPrefix],
      }),
    );
    // Finding the Runtime by name. ListAgentRuntimes has no resource type, so it takes "*"; it returns
    // names, ids, ARNs and status, nothing else.
    // In a policy of its own, attached to the handler's role below too (see RuntimeUnscopedActions).
    const findRuntime = new iam.Policy(this, 'FindAgentRuntime', {
      roles: [invokeWorkerFn.role!],
      statements: [
        new iam.PolicyStatement({
          sid: 'FindAgentRuntime',
          actions: ['bedrock-agentcore:ListAgentRuntimes'],
          resources: ['*'],
        }),
      ],
    });
    turns.grantWriteData(invokeWorkerFn);
    connections.grantReadWriteData(invokeWorkerFn);
    socketStage.grantManagementApiAccess(invokeWorkerFn);

    const invokeApiFn = new lambda.Function(this, 'InvokeApiFn', {
      runtime: lambda.Runtime.PYTHON_3_14,
      handler: 'index.handler',
      code: invokeApiCode,
      // Records a turn and hands it off; it never waits for a turn, so it needs no headroom. The
      // handoff's client (_HANDOFF_CLIENT_CONFIG in invoke_api/index.py) gives up inside this, so its
      // error path runs; change the two together.
      timeout: cdk.Duration.seconds(15),
      memorySize: 256,
      environment: {
        AGENT_RUNTIME_NAME: runtimeName,
        TURNS_TABLE: turns.tableName,
        WORKER_FUNCTION_NAME: invokeWorkerFn.functionName,
      },
      logGroup: new logs.LogGroup(this, 'InvokeApiLogs', {
        retention: logs.RetentionDays.ONE_WEEK,
        removalPolicy: cdk.RemovalPolicy.DESTROY,
      }),
      description: 'OrderDesk Invoke API handler - authenticated entry point',
    });
    findRuntime.attachToRole(invokeApiFn.role!);
    turns.grantReadWriteData(invokeApiFn);
    invokeWorkerFn.grantInvoke(invokeApiFn);

    // Cognito JWT authorizer — only signed-in users reach the handler. For Cognito access tokens the
    // audience is validated against the app client id (client_id claim). It guards every route, so the
    // verified identity is the only source of the rep id.
    const jwtAuthorizer = new HttpJwtAuthorizer('InvokeApiJwtAuthorizer', issuer, {
      jwtAudience: [clientId],
    });
    // Access tokens only. The JWT authorizer cannot tell an access token from an ID token (both name
    // this client), but only an access token carries a scope: `openid` on the SPA's (the code flow),
    // `aws.cognito.signin.user.admin` on the scripts' (the admin sign-in API). A route that requires
    // one of them refuses an ID token.
    const accessTokenScopes = ['openid', 'aws.cognito.signin.user.admin'];

    const httpApi = new HttpApi(this, 'InvokeApi', {
      description: 'OrderDesk assist Invoke API',
      createDefaultStage: false,
      // Demo trade-off: origin is "*" because the SPA's CloudFront domain is created later and the
      // JWT authorizer is the real gate. Tighten to the SPA origin for production.
      corsPreflight: {
        allowOrigins: ['*'],
        // idempotency-key: the SPA mints one per Send (see frontends/assist/src/api.ts).
        allowHeaders: ['authorization', 'content-type', 'idempotency-key'],
        allowMethods: [CorsHttpMethod.POST, CorsHttpMethod.GET, CorsHttpMethod.OPTIONS],
      },
    });
    const invokeIntegration = new HttpLambdaIntegration('InvokeApiIntegration', invokeApiFn);
    // POST submits a turn (202 + turnId). GET /chat says whether the agent is online. GET a turn is the
    // catch-up read for a client that missed the push (and what the verify scripts use).
    httpApi.addRoutes({
      path: '/chat',
      methods: [HttpMethod.POST, HttpMethod.GET],
      integration: invokeIntegration,
      authorizer: jwtAuthorizer,
      authorizationScopes: accessTokenScopes,
    });
    const [turnReadRoute] = httpApi.addRoutes({
      path: '/chat/{turnId}',
      methods: [HttpMethod.GET],
      integration: invokeIntegration,
      authorizer: jwtAuthorizer,
      authorizationScopes: accessTokenScopes,
    });
    const turnReadResource = turnReadRoute.node.defaultChild;
    if (
      !cdk.CfnResource.isCfnResource(turnReadResource) ||
      turnReadResource.cfnResourceType !== 'AWS::ApiGatewayV2::Route'
    ) {
      throw new Error('Expected the turn read route to contain an API Gateway V2 route');
    }
    // Preserve the pre-turnId CloudFormation identity so an existing route updates in place. API
    // Gateway rejects create-before-delete replacement because two sibling variable routes conflict.
    // The legacy-looking logical ID is resource identity only; jobId is not a supported wire alias.
    turnReadResource.overrideLogicalId('InvokeApiGETchatjobIdF1D49D30');

    const invokeApiAccessLogs = new logs.LogGroup(this, 'InvokeApiAccessLogs', {
      retention: logs.RetentionDays.ONE_WEEK,
      removalPolicy: cdk.RemovalPolicy.DESTROY,
    });
    const invokeApiStage = httpApi.addStage('DefaultStage', {
      stageName: '$default',
      autoDeploy: true,
      detailedMetricsEnabled: true,
      throttle: { rateLimit: 20, burstLimit: 40 },
      accessLogSettings: {
        destination: new LogGroupLogDestination(invokeApiAccessLogs),
        // Record who used which route without headers, messages, tokens, query values, or replies.
        format: AccessLogFormat.custom(
          JSON.stringify({
            requestId: AccessLogField.contextRequestId(),
            sourceIp: AccessLogField.contextIdentitySourceIp(),
            requestTime: AccessLogField.contextRequestTime(),
            method: AccessLogField.contextHttpMethod(),
            route: AccessLogField.contextRouteKey(),
            repSubjectId: AccessLogField.contextAuthorizerClaims('sub'),
            status: AccessLogField.contextStatus(),
            responseLength: AccessLogField.contextResponseLength(),
          }),
        ),
      },
    });

    this.invokeApiUrl = `${invokeApiStage.url}chat`;

    // ---- Outputs: what the session and scripts/session/capture_values.sh read ----------------------------

    new cdk.CfnOutput(this, 'InvokeApiUrl', {
      value: this.invokeApiUrl,
      description:
        'Invoke API chat endpoint (POST a turn; GET the agent status; GET /chat/{turnId})',
      exportName: `${props.appName}-invoke-api-url`,
    });
    new cdk.CfnOutput(this, 'AnswerWebSocketUrl', {
      value: this.answerWebSocketUrl,
      description: 'Browser WebSocket answer channel (wss://) for finished turns',
      exportName: `${props.appName}-answer-websocket-url`,
    });
    new cdk.CfnOutput(this, 'InvokeWorkerFunctionName', {
      value: invokeWorkerFn.functionName,
      description: 'Invoke API worker (reserved concurrency 0 is the kill switch)',
      exportName: `${props.appName}-invoke-worker-fn`,
    });
    new cdk.CfnOutput(this, 'GatewayRoleArn', {
      value: gatewayRole.roleArn,
      description: 'Execution role for the Gateway built live',
    });
    new cdk.CfnOutput(this, 'InterceptorArn', {
      value: interceptorFn.functionArn,
      description: 'The Gateway interceptor Lambda',
    });
    new cdk.CfnOutput(this, 'AgentRuntimeRoleArn', {
      value: runtimeRole.roleArn,
      description: 'Execution role for the Runtime built live',
    });
    // The DockerImageAsset lives in the shared CDK assets repo, tagged by content hash (not `:latest`),
    // so the exact URI is surfaced rather than guessed.
    new cdk.CfnOutput(this, 'AgentImageUri', {
      value: agentImage.imageUri,
      description: 'ECR URI of the agent container image (Runtime console "Container image")',
      exportName: `${props.appName}-agent-image-uri`,
    });
    new cdk.CfnOutput(this, 'MemoryId', {
      value: memoryId,
      description: 'AgentCore Memory id (short-term events + semantic long-term recall)',
      exportName: `${props.appName}-memory-id`,
    });
    // The agent container runs under the AWS Distro for OpenTelemetry, which sends the agent's spans to
    // CloudWatch GenAI Observability. Account-level CloudWatch Transaction Search must be enabled once
    // (a documented pre-req); this output is the console entry point.
    new cdk.CfnOutput(this, 'ObservabilityConsoleUrl', {
      value: `https://${this.region}.console.aws.amazon.com/cloudwatch/home?region=${this.region}#gen-ai-observability:agent-core`,
      description: 'CloudWatch GenAI Observability console for the AgentCore Runtime traces',
    });
  }
}
