# Deployment Lambdas

Lambdas that run **only during `cdk deploy`** — CloudFormation **custom-resource providers** that
provision or configure resources at deploy time, then never run again while the demo serves traffic.
They are not on any user request path.

| Folder              | Provisions (custom resource)                                                                          |
| ------------------- | ----------------------------------------------------------------------------------------------------- |
| `agentcore_memory/` | Creates AgentCore **Memory** (short-term events + semantic long-term strategy).                       |
| `user_seeder/`      | Seeds the Cognito demo users (Mary Major / John Stiles) and their per-user Secrets Manager passwords. |
| `cognito_callback/` | Registers the CloudFront URL as a Cognito callback + logout URL on the SPA app client.                |

The AgentCore **Gateway** and **Runtime** have no provisioner: CDK does not create them. They are built
live in the session, or by `scripts/steps/finalize.sh` (one script per step, in `scripts/steps/`). The
request-path Lambdas live in `../runtime/`.

`agentcore_memory/` declares its direct `boto3` pin in `requirements.txt`; `requirements.lock`
contains the complete target-platform graph and hashes that `infra/lib/bundling.ts` installs. The
others are plain assets that use the Lambda runtime's own `boto3`.
