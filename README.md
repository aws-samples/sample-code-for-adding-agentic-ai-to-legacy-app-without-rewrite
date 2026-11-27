# Adding agentic AI to your legacy app without a rewrite

Companion code for **MAM336**, a code talk at [AWS re:Invent 2026](https://aws.amazon.com/events/reinvent/)
(Level 300). The session builds an AI agent in front of an existing application, live, without changing
the application.

> **This is sample code, for non-production usage. Work with your security and legal teams to meet your
> organizational requirements before deployment.**
>
> The stack is demo-grade: it keeps defaults that make a live demo simple and quick to tear down, listed
> in [Hardening for production](#hardening-for-production). Deploying it creates billable resources;
> see [Cost](#cost) and [Clean up](#clean-up).

## Architecture

![OrderDesk architecture](architecture.png)

## What it shows

_AnyCompany OrderDesk_ is a legacy order-management application: FastAPI on Amazon ECS, with Amazon
Aurora PostgreSQL. Its support reps refund a fee through a slow, five-step wizard in a deliberately dated
web console. The application stays exactly as it is. In front of it, on
[Amazon Bedrock AgentCore](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/what-is-bedrock-agentcore.html),
an agent lets the same rep say _"Refund the $12 expedited-shipping fee on order 10473"_ in a chat app,
Assist, and get the same refund: through the application's own API, as that rep, under the
application's own authorization.

- **AgentCore Gateway** exposes one **OrderDesk OpenAPI-backed MCP target**. MCP is the
  Gateway-facing protocol, **REST API** is the console target category, and the OpenAPI schema generates
  the four qualified tools the agent may use; this is neither an API Gateway REST API nor an HTTP
  passthrough target. It accepts only Cognito access tokens for signed-in OrderDesk reps.
- **One AgentCore Gateway interceptor Lambda**, registered at the REQUEST and RESPONSE interception
  points, enforces two separate policies. The REQUEST handler receives the inbound request headers and
  must explicitly return the rep's unchanged `Authorization` header in
  `transformedGatewayRequest.headers`; `Authorization` cannot be added to a target header allowlist and
  reaches the target only when the interceptor returns it. See
  [Header propagation with Gateway](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/gateway-headers.html#gateway-headers-interceptor-propagation).
  The handler also supplies each refund's `Idempotency-Key`. The RESPONSE handler replaces customer
  email, phone, and address fields with `[redacted]` before the model sees them.
- **AgentCore Runtime** hosts the OrderDesk agent, written with
  [Strands Agents](https://strandsagents.com/) (`services/agent`). The model is Claude Sonnet 4.6 on
  Amazon Bedrock.
- **AgentCore Memory** keeps short-term context for one conversation and long-term rep facts in a
  rep-specific namespace across conversations. Customer complaint history comes from the live tickets
  tool, not Memory; long-term recall is configured but not demonstrated in the facilitated session.
- **The Assist Invoke API** (an API Gateway HTTP API with a Cognito JWT authorizer, a handler and a
  worker Lambda function, and a DynamoDB turns table) accepts each chat submission, and **the Assist
  answer WebSocket** (an API Gateway WebSocket API) pushes the accepted turn's answer to the page.
- **The legacy application stays behind its existing web boundary, without a new API facade.** A
  CloudFront VPC origin reaches its internal ALB in dedicated isolated subnets. AgentCore Gateway calls
  that HTTPS endpoint, while the legacy console keeps browser calls same-origin through its own
  CloudFront `/api/*` behavior. FastAPI validates every business request's Cognito token and applies
  the rep's group authorization. The complete legacy route surface remains present, including the
  deliberately broad PATCH; only the curated four-operation OpenAPI document becomes agent tools.
- **The legacy application still decides.** A rep without the refund capability asks for the same
  refund and gets the legacy application's own 403, in its own words.

## Supplemental resources

- [Workshop: Getting Started with Amazon Bedrock AgentCore](https://catalog.workshops.aws/agentcore-getting-started/en-US)
- [Workshop: Diving Deep into Bedrock AgentCore](https://catalog.workshops.aws/agentcore-deep-dive/en-US)
- [Code sample: Amazon AgentCore Browser – Legacy Automation](https://github.com/aws-samples/sample-agentcore-browser-legacy-automation)
- [Code sample: Amazon WorkSpaces Applications with agent access](https://github.com/aws-samples/sample-code-for-workspaces-agent-access)

## Prerequisites

- An AWS account you can deploy to and delete from. The default Region is `us-west-2`; see
  [Configuration](#configuration-account-region-app-name-model) for others. The Region must support
  [CloudFront VPC origins](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/private-content-vpc-origins.html#vpc-origins-supported-regions).
  Because VPC Block Public Access also blocks CloudFront VPC-origin traffic, this demo creates temporary
  `allow-bidirectional` exclusions for exactly the two isolated origin subnets. Those subnets retain no
  internet route, the ALB remains internal, and its security group accepts only CloudFront origin
  traffic; CloudFormation removes the exclusions on teardown. Review this explicit safety-control
  exception before deployment and use a dedicated demo account.
  On first use, CloudFront creates
  [`AWSServiceRoleForCloudFrontVPCOrigin`](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/using-service-linked-roles.html#slr-permissions),
  so the deployment principal must be allowed to create that service-linked role unless it exists.
- Model access in that Region for
  [Claude Sonnet 4.6](https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-anthropic-claude-sonnet-4-6.html),
  which the agent calls through the supported US cross-Region inference profile
  `us.anthropic.claude-sonnet-4-6`.
- [Node.js 26 LTS](https://nodejs.org/en/about/previous-releases) with npm;
  [Python 3.14](https://docs.aws.amazon.com/lambda/latest/dg/lambda-runtimes.html) and
  [uv](https://docs.astral.sh/uv/); the
  [AWS CLI v2](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html);
  [jq](https://jqlang.org/download/) and [curl](https://curl.se/docs/install.html).
- Docker or Finch, running: the deploy builds two arm64 container images. With Finch, prefix the deploy
  with `CDK_DOCKER=finch`.
- The account and Region [bootstrapped for CDK](https://docs.aws.amazon.com/cdk/v2/guide/bootstrapping.html)
  once: `npx cdk bootstrap aws://<account-id>/us-west-2`.
- Optional, for the agent's traces in CloudWatch GenAI Observability:
  [CloudWatch Transaction Search](https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/Enable-TransactionSearch.html)
  enabled once per Region.

Run the commands below with credentials for the target account, from the repository root. The session
scripts use one explicit profile and Region and discard ambient static credentials that could override
it:

```bash
export ORDERDESK_AWS_PROFILE=default
export ORDERDESK_AWS_REGION=us-west-2
source scripts/session/_aws_context.sh
```

## Deploy

```bash
npm install
# The Python virtual environments (below) for the step scripts, the verify scripts and the tests
npm run deploy                        # builds; CDK asks before broadening permissions or ingress
scripts/session/capture_values.sh     # writes the values sheet, /tmp/oc.env
npm run finalize                      # builds the Gateway, its target and the Runtime (a few minutes)
```

The default deploy passes `--require-approval broadening`, so CDK pauses before deploying IAM or
security-group changes that broaden access. After an automation job has reviewed the synthesized
templates and diff, it can use the explicit non-interactive path:

```bash
npm run deploy:automation             # builds, then deploys with --require-approval never
```

Do not use the automation command merely to bypass an interactive security review.

At any point before or during the facilitated session, the read-only checker shows the inferred stage,
validates the control-plane configuration and prints only actionable hints:

```bash
services/agent/.venv/bin/python scripts/session/check_livecoding.py
```

`npm run deploy` deploys seven stacks (`orderdesk-network`, `-data`, `-auth`, `-legacy-app`,
`-legacy-frontend`, `-assist-frontend` and `-agentcore`) and never creates the Gateway or the Runtime.
Skip `npm run finalize` only when building those two resources manually in the AgentCore console. The
values sheet contains every value the forms require, and the Gateway page provides the Gateway URL for
the Runtime form. cdk-nag's AWS Solutions rules run inside the CDK app on every synth, so an
unsuppressed finding stops the deploy (see [`DEVELOPMENT.md`](DEVELOPMENT.md)).

## Try it

`source /tmp/oc.env` gives you the OrderDesk legacy console URL (`$LEGACY_CONSOLE_URL`) and the
Assist SPA URL (`$ASSIST_URL`). Both apps sign in with
the same two demo users. Their passwords are generated at deploy time and stored in AWS Secrets Manager:

```bash
aws secretsmanager get-secret-value --secret-id orderdesk/demo-users/mary \
  --query SecretString --output text | jq -r .password
```

| User                      | Secret                      | May refund |
| ------------------------- | --------------------------- | ---------- |
| `mary_major@example.com`  | `orderdesk/demo-users/mary` | yes        |
| `john_stiles@example.com` | `orderdesk/demo-users/john` | no         |

- **The legacy console:** Refund Wizard → order `10473` → the expedited-shipping line → a reason code,
  up to the confirm step. Stop there: Assist issues the same refund in one sentence.
- **Assist**, once the Runtime exists: sign in as Mary and ask _"Is order 10473 running late?"_, _"Has
  this customer complained before?"_ and _"Refund the $12 expedited-shipping fee on order 10473."_ Expand
  the tool calls under each answer. Then sign in as John and ask for the same refund.
- **The checks:** `scripts/verify/verify_gateway_relay.py` (Step 3), `verify_demo_flow.py` (the refund
  through the Invoke API), `verify_answer_socket.py` (the push to the page) and `verify_idempotency.py`
  (the key chain). Run them with the agent's virtual environment, for example
  `services/agent/.venv/bin/python scripts/verify/verify_demo_flow.py`. They issue real refunds on order
  10473, and they mint the demo users' tokens by briefly enabling an admin sign-in flow on the Cognito
  app client. See [`scripts/README.md`](scripts/README.md).

To go back to the starting point, run `scripts/session/rearm_livecoding.sh`. Before deleting anything
it prints and verifies the selected profile, account, Region, stack and complete deletion plan; an
expired token, access failure or wrong context is named and causes no changes. It then deletes the
Runtime and Gateway (and the Runtime's log groups), resets the Memory, and resets the demo data so order
10473 has no refunds. It takes a few minutes. If it stops with "still listed after 90 s", wait a minute
and run it again: a deleted name takes a moment to disappear.

## Clean up

CloudFormation doesn't own the Gateway or the Runtime, so delete them before the stacks:

```bash
scripts/session/rearm_livecoding.sh --delete-only   # the Gateway, the Runtime and the Runtime's log groups
npm run destroy                                     # cdk destroy --all --force: about 20 to 30 minutes
```

If the legacy-app stack is already absent, `--delete-only` fails closed until
`ORDERDESK_EXPECTED_ACCOUNT_ID` explicitly matches the current STS account.

`npm run destroy` deletes the Memory too. The demo users' secrets stay in Secrets Manager
for their recovery window, and the CDK bootstrap stack stays in the account.

## Cost

While it is deployed, part of the stack runs around the clock: an Aurora PostgreSQL Serverless v2
cluster (0.5 to 2 ACUs), one NAT gateway, an internal Application Load Balancer and one ARM64 Fargate
task (0.5 vCPU, 1 GB).

### Example monthly estimate: US West (Oregon)

The following estimate uses public on-demand prices checked on **November 12, 2026**, a 730-hour month,
and light demo traffic. It assumes Aurora remains at its 0.5-ACU minimum, 10 GB of database storage,
one million database I/O requests, 1 GB through the NAT gateway, one average ALB capacity unit, and
three stored secrets.

| Component                                                                         | Assumption                                                             | Approximate monthly cost |
| --------------------------------------------------------------------------------- | ---------------------------------------------------------------------- | -----------------------: |
| [Aurora Serverless v2](https://aws.amazon.com/rds/aurora/pricing/) compute        | 0.5 ACU × $0.12 per ACU-hour                                           |                   $43.80 |
| Aurora storage and I/O                                                            | 10 GB × $0.10, plus 1 million I/O requests × $0.20                     |                    $1.20 |
| [NAT gateway](https://aws.amazon.com/vpc/pricing/)                                | $0.045 per hour, plus 1 GB × $0.045                                    |                   $32.90 |
| Public IPv4 address                                                               | One in-use address for the NAT gateway × $0.005 per hour               |                    $3.65 |
| [Application Load Balancer](https://aws.amazon.com/elasticloadbalancing/pricing/) | $0.0225 per hour, plus one LCU × $0.008 per hour                       |                   $22.27 |
| [Fargate](https://aws.amazon.com/fargate/pricing/)                                | Linux/ARM: 0.5 vCPU × $0.03238 per hour, plus 1 GB × $0.00356 per hour |                   $14.42 |
| [Secrets Manager](https://aws.amazon.com/secrets-manager/pricing/)                | Three secrets × $0.40                                                  |                    $1.20 |
| **Estimated always-on subtotal**                                                  | Excludes request-based services and taxes                              |           **about $120** |

The always-on subtotal is about **$4 per 24 hours**. Actual cost rises when Aurora scales above 0.5
ACU or the deployment processes more traffic. Each agent turn also adds
[Amazon Bedrock](https://aws.amazon.com/bedrock/pricing/) model charges and
[AgentCore](https://aws.amazon.com/bedrock/agentcore/pricing/) Runtime, Gateway and Memory usage.
CloudFront, Lambda, API Gateway, DynamoDB, ECR, CloudWatch, data transfer, and request charges are not
included in the subtotal; they should remain small only for a lightly used demo. Free Tier credits and
discounts are also excluded. Recalculate for your usage and Region with the
[AWS Pricing Calculator](https://calculator.aws/), and [clean up](#clean-up) when you're done.

## Hardening for production

The stack shows the integration, not a production deployment. Before you build on it:

- **Authorization stays in your application, and it's coarse here.** The refund endpoint checks one
  Cognito group and that the amount is above zero: no ceiling, no check against the order total, no
  restriction on which order. Any rep can read any order. A prompt injection can't take the agent past
  the rep's own permissions, but it can misuse them. Put controls on money-moving writes that the agent
  can't reach (an amount ceiling, a line-item match, a human confirmation above a threshold), and audit
  what your API lets a rep read.
- **The deliberately over-broad `PATCH /orders/{order_id}` remains part of the legacy application's
  authenticated API, but it is not an AgentCore tool.** That is the teaching point: a legacy OpenAPI
  document is not automatically a safe tool grant. Remove the endpoint or add a separate operations
  policy before exposing this architecture to real users; the demo relies on application auth and the
  Gateway's four-operation ingestion allowlist, not a second route facade.
- **Idempotency covers one submission or agent turn, not the business operation.** A rep retrying after
  an unknown outcome starts a new operation. Use a durable refund-intent ID across channels and retries,
  expose operation status, and enforce cumulative refund limits in the application.
- **The Assist APIs have aggregate stage throttles, not per-rep or model-cost limits; the legacy
  CloudFront endpoint has neither.** Add WAF rate-based rules, per-rep quotas, payload bounds, budgets,
  concurrency controls and alarms before exposing a consequential agent or legacy API.
- **The interceptor redacts three fields by name.** Replace it with a per-tool allowlist of the fields
  the model may see.
- **Exception-level debugging is on** for the Gateway, so the application's error bodies reach the model
  and the browser. Turn it off, or keep the status and drop the body in the response interceptor.
- **Cognito runs without MFA** and with two seeded users, and the verify scripts briefly enable an admin
  sign-in flow on the app client. Don't do that to a production client.
- **The web task still uses the cluster's administrative database credential**, because it runs
  migrations at startup. Aurora rejects plaintext sessions and the client uses `sslmode=verify-full`
  with AWS's RDS CA bundle, but production should split migration from serving and grant the web
  identity only table-level runtime privileges.
- **The legacy task can reach any IPv4 destination on TCP 443.** It needs changing AWS service
  endpoints for image pulls, Secrets Manager, logs and Cognito JWKS, and a security group cannot prove
  that a port-443 destination is AWS or even TLS. Production should use VPC endpoints, an egress proxy
  or firewall, and destination policies appropriate to its threat model.
- **Demo-scope infrastructure:** no AWS WAF or CloudFront/S3/ALB/VPC flow access logs,
  CloudFront's default certificate on all three distributions, AWS-managed encryption keys, no
  point-in-time recovery or versioning, and removal policies that delete data on destroy. The Assist
  HTTP API retains attributed metadata-only access logs, detailed metrics and aggregate throttles. The
  answer WebSocket retains handler logs, metrics and throttles without changing the account-wide API
  Gateway logging role. The legacy API deliberately has no API Gateway facade: CloudFront privately
  reaches its internal ALB through a VPC origin, and FastAPI owns JWT validation and authorization.
  To work in the stage account's ingress-blocked VPC, the stack temporarily excludes only the two
  isolated origin subnets from VPC BPA; do not copy that exception into production without review.
  The three AWS-provided `cloudfront.net` URLs inherit CloudFront's fixed `TLSv1` minimum policy;
  raising that viewer floor requires owned domains and certificates. The VPC-origin-to-ALB and
  ALB-to-task hops use HTTP inside private subnets. Every accepted finding is listed with its reason in
  [`infra/lib/nag.ts`](infra/lib/nag.ts) and [`.checkov.yaml`](.checkov.yaml); work through both lists
  rather than inherit them.
- **The Runtime's log groups** hold the application's error messages and the reps' ids (the agent's
  telemetry leaves the conversation and the system prompt out). The service creates them without a
  retention period; `scripts/session/rearm_livecoding.sh` deletes them.

## Configuration (account, Region, app name, model)

Nothing is pinned to an AWS account or Region: the demo deploys wherever your credentials point.

| Knob         | Where                                                            | Default                          | Effect                                                                                                                                                                                                                                                                            |
| ------------ | ---------------------------------------------------------------- | -------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Account**  | `CDK_DEFAULT_ACCOUNT` (from your credentials)                    | current caller                   | The account the stacks deploy into. CDK reads it from the credentials you deploy with.                                                                                                                                                                                            |
| **Region**   | `-c region=<region>` context (`infra/cdk.json` sets the default) | `us-west-2`                      | The Region for every stack. The shell scripts read `AWS_REGION` (default `us-west-2`).                                                                                                                                                                                            |
| **App name** | `-c appName=<name>` context                                      | `orderdesk`                      | Prefix for stack names (`<appName>-auth`, `<appName>-agentcore`, …), CloudFormation exports, demo-user secret paths (`<appName>/demo-users/…`), the Cognito domain prefix (`<appName>-<account-id>`), and the Runtime name the Assist Invoke API looks for (`<appName>_runtime`). |
| **Model**    | `MODEL_ID`, exported before `scripts/session/capture_values.sh`  | `us.anthropic.claude-sonnet-4-6` | The Runtime's `MODEL_ID` environment variable (Step 4, `scripts/steps/create_runtime.sh`). The OrderDesk agent's own default is the same id.                                                                                                                                      |

The demo users and the seed data use only fictitious names (reps **Mary Major** and **John Stiles**;
customers **Martha Rivera**, **Saanvi Sarkar**, **Mateo Jackson**, **Sofía Martínez**, **Diego Ramirez**
and **Akua Mansa**), all with `@example.com` addresses. Account ids in the docs and tests, such as
`111122223333`, are placeholders.

### Deploying to another account or Region

```bash
# 1. Point your credentials at the target account; the CDK CLI takes the account from them
aws sts get-caller-identity --query Account --output text

# 2. Bootstrap that account and Region once
npx cdk bootstrap aws://<account-id>/<region>

# 3. Deploy, choosing the Region (and optionally a distinct app name to run side by side). Pass the
#    flags to the infra workspace: `npm run deploy -- -c …` at the root does not reach cdk.
npm run build && npm run deploy -w infra -- -c region=<region> -c appName=<name>
```

- Enable Bedrock model access in the target Region, and pick a Region where AgentCore, the model and
  CloudFront VPC origins are available. The stack creates two subnet-scoped VPC BPA exclusions even
  when account-level BPA is off, so a future policy change cannot silently break the origin. The
  account must permit exclusions, and this exception belongs only in an approved demo account.
- Use a **distinct `appName`** for a second copy in the same account, so stack names, exports and secret
  paths don't collide. The shell scripts (`capture_values.sh`, `finalize.sh` and `steps/`,
  `rearm_livecoding.sh`, `reset_demo_data.sh`) use the default names (`orderdesk-*` stacks,
  `orderdesk-gateway`, `orderdesk-api-target`, `orderdesk_runtime`), so the step scripts and the re-arm
  run only on the default `appName`; the Python scripts follow `ORDERDESK_APP_NAME`. Another `appName`
  must be lowercase letters and digits: the Runtime name `<appName>_runtime` allows no hyphen, and stack
  names and the Cognito domain allow no underscore.

### Running the verify and reset scripts elsewhere

The `scripts/` helpers resolve every identifier (the Cognito pool and client ids, the demo-user secret
names, the Assist Invoke API URL, the Memory id, the legacy application's URL) from the deployed **stack
outputs**, and find the AgentCore Gateway and Runtime by name (`<appName>-gateway`,
`<appName>_runtime`). `$AGENTCORE_GATEWAY_MCP_URL`, `$RUNTIME_ARN` and `$MEMORY_ID` win over those
lookups when set. Two environment variables choose the deployment:

- `AWS_REGION`: the Region to target (default `us-west-2`).
- `ORDERDESK_APP_NAME`: the `appName` you deployed with (default `orderdesk`).

```bash
AWS_REGION=eu-west-1 services/agent/.venv/bin/python scripts/verify/verify_demo_flow.py
```

## Local Python environments (venvs)

`npm run deploy` doesn't need them: it builds the legacy application and the agent as container images.
You need them for the local test suites and for `scripts/` (the step scripts' spec normalizer, the
verify scripts and the resets), so `npm run finalize` and a re-arm need the agent's environment. They are
git-ignored; create them once after cloning:

```bash
# The agent: services/agent tests, and everything under scripts/ (the step and re-arm scripts use it)
uv sync --project services/agent --python 3.14 --extra dev --locked

# The legacy application: services/legacy-app tests
uv sync --project services/legacy-app --python 3.14 --extra dev --locked

# The infra Lambda functions: infra/lambdas and scripts/tests (mocked boto3)
python3.14 -m venv .venv-infra
.venv-infra/bin/pip install 'boto3==1.44.0' 'pytest==9.2.0' 'PyJWT[crypto]==2.15.1'
```

`scripts/` can also run in its own environment, from the hash-locked `scripts/requirements.lock`:

```bash
python3.14 -m venv scripts/.venv
scripts/.venv/bin/pip install --require-hashes -r scripts/requirements.lock
PY=scripts/.venv/bin/python npm run finalize    # points the step scripts at it
```

## Repository layout

```
infra/       AWS CDK v2 (TypeScript): the session's starting point
  bin/       orderdesk.ts: builds the app and applies cdk-nag
  lib/       the seven stacks (build-app.ts composes them; nag.ts holds the cdk-nag rules and suppressions)
  lambdas/
    runtime/     functions on the request path: the Assist Invoke API, the Assist answer WebSocket, the AgentCore Gateway interceptor
    deployment/  deploy-time custom-resource providers: the Memory, the demo-user seeder, the Cognito callback
services/
  legacy-app/  AnyCompany OrderDesk, the FastAPI application the agent wraps
  agent/       the Strands agent hosted on AgentCore Runtime
frontends/
  assist/          Assist, the chat app (Vite + React + TypeScript)
  legacy-console/  the deliberately dated legacy console (Vite + React + TypeScript)
scripts/     steps/ (one script per build step, and finalize.sh), session/ (the values sheet, the re-arm,
             the resets), verify/ (live checks), quality/ (dev-checks.sh), tests/ (the spec normalizer)
```

## Development

[`DEVELOPMENT.md`](DEVELOPMENT.md) covers the test suites and `npm run checks`, the repository's lint,
type and static-security report.

## Security

See [SECURITY.md](SECURITY.md) for vulnerability-reporting instructions.

## License

This project is licensed under the MIT No Attribution (MIT-0) License. See [LICENSE](LICENSE).
