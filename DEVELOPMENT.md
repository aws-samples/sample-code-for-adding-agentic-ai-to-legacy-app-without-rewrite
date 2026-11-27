# Development

## Test suites

Each suite is local: AWS is mocked or faked, and none needs a deployed stack. Create the venvs first
(root `README.md`, "Local Python environments").

| Suite                   | What it covers                                                                                                                                                | Run (from the repo root)                                 |
| ----------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------- |
| Agent                   | `services/agent`: the agent loop with injected MCP-client and model factories, Memory, the system instructions, the Runtime entry point                       | `(cd services/agent && .venv/bin/python -m pytest)`      |
| Legacy application      | `services/legacy-app`: auth, read authorization, refunds and their idempotency, the over-broad PATCH, migrations, seed, OpenAPI                               | `(cd services/legacy-app && .venv/bin/python -m pytest)` |
| Infra Lambdas           | `infra/lambdas`: the Assist Invoke API, Assist answer WebSocket, AgentCore Gateway interceptor, Memory provisioner, Cognito callback, and seeder              | `.venv-infra/bin/python -m pytest infra/lambdas`         |
| Scripts                 | `scripts/tests`: the spec normalizer (`normalize_openapi.py`, `openapi_support.py`)                                                                           | `.venv-infra/bin/python -m pytest scripts/tests`         |
| Infra (jest)            | `infra/test`: CDK assertions per stack, and `nag.test.ts`, which asserts zero cdk-nag errors and that a new wildcard on a reviewed role still fails the synth | `npm test -w infra`                                      |
| Assist (vitest)         | `frontends/assist/src`: config, the Assist Invoke API client and Assist answer WebSocket (through `src/tests/fakeSocket.ts`), online check, and chat UI       | `npm run test -w @orderdesk/assist-frontend`             |
| Legacy console (vitest) | `frontends/legacy-console/src`: the five-step refund wizard and its postbacks, PKCE sign-in/out, boot, config, and deliberate latency                         | `npm run test -w @orderdesk/legacy-console`              |

`npm test` at the root runs the three workspace suites (jest, and vitest in each SPA). The jest synth is
hermetic: jest sets `JEST_WORKER_ID`, which makes `lib/bundling.ts` skip its containerised
`pip install`.

## Code quality and static security checks

```bash
npm run checks        # report only — never modifies files
npm run checks:fix    # additionally auto-format and apply safe lint fixes
```

Reports land in `out/` (git-ignored, wiped and regenerated on every run):

| Path                   | Contents                                                           |
| ---------------------- | ------------------------------------------------------------------ |
| `out/SUMMARY.md`       | pass/findings table, one row per check, linking every log          |
| `out/logs/*.log`       | raw output of each individual check                                |
| `out/logs/eslint.json` | machine-readable ESLint report                                     |
| `out/cdk-nag/synth/`   | the synthesized CloudFormation templates cfn-lint and checkov read |

### The quality runner is a report generator, not a gate

- **It always exits 0**, including when checks report findings. Findings are data, not build failures.
- It is **not** referenced by `npm run build`, `npm test`, `npm run synth`, `npm run deploy`, or any
  CI or deploy path. There is no CI in this repo, and this quality runner does not add one.
- `npm run checks` never modifies tracked files. Only `npm run checks:fix` writes, and only through
  Prettier, `eslint --fix`, `ruff check --fix` and `ruff format`.
- **cdk-nag is the exception, and it lives in the CDK app, not here.** It gates every synth and deploy
  (next section); the quality runner only reports what it found.

### cdk-nag gates the deploy

`infra/bin/orderdesk.ts` calls `applyCdkNag(app, built)` from `infra/lib/nag.ts`, so cdk-nag's AWS
Solutions rules run on **every** synth, `cdk deploy` included. An unsuppressed finding is an error
annotation, and the CDK CLI refuses to synth, and so to deploy, an app with one. That is deliberate: the
stack is deployed to one account for a session, and a new finding should stop the deploy so it gets
looked at.

- **Every suppression carries its reason**, at one of three scopes in `nag.ts`:
  - **Per construct**, for resources `aws-cdk-lib` synthesizes for us (the custom-resource Provider
    framework, `BucketDeployment`'s uploader, and the `AwsCustomResource` singleton that resolves
    CloudFront's managed origin prefix list): IAM4, IAM5 and L1, whatever they find inside that
    construct, because the library owns those policies and runtimes.
  - **Per resource**, for L1 on authored Python functions: Python 3.14 is the latest generally
    available Lambda Python runtime. cdk-nag currently treats a public-preview runtime as the latest
    even though AWS says preview runtimes have no Lambda SLA or Technical Support and should not be
    used for production workloads. Also per resource and finding for IAM: `REVIEWED_IAM` lists each
    resource with IAM4 or IAM5 findings and the exact finding ids accepted there (`suppressReviewedIam`, as `appliesTo`; a
    `{region}` or `{account}` placeholder becomes a regex, because `cdk deploy` renders the account id
    where an account-less synth, like the unit tests', renders `<AWS::AccountId>`):
    `AWSLambdaBasicExecutionRole` on the nine Lambda roles that use CDK's default, and each reviewed
    wildcard, such as `Resource::*` on `FindAgentRuntime` or
    `Resource::arn:aws:bedrock-agentcore:{region}:{account}:runtime/orderdesk_runtime-*` on the worker's
    role. `nag.test.ts` synthesizes with an account, as a deploy does, and its IAM-gate test without
    one. Also per resource: APIG4 on the WebSocket `$disconnect` route (API Gateway takes an authorizer
    on `$connect` only), and APIG1 on the answer WebSocket stage (logging would overwrite the
    Region/account-wide API Gateway CloudWatch role). The legacy API has no API Gateway facade;
    FastAPI authenticates its business routes behind a private CloudFront VPC origin.
  - **Per stack**, only for demo-scope rules that are stack-wide choices (`suppressDemoScope`): edge
    protection and non-API access logs CFR1–3, S1, ELB2, VPC7; the default CloudFront certificate
    CFR4–5; PITR, deletion protection and rotation DDB3, RDS10, SMG4; MFA, the Plus tier and IAM DB
    auth COG2, COG8, RDS6; ECS2 (the legacy task's plain environment variables are non-secret). The
    Assist HTTP API has attributed metadata-only access logs, detailed metrics and throttles. The
    answer WebSocket keeps handler logs, detailed metrics and throttles without an account-wide
    access-log role. No IAM rule is accepted per stack.
- **What fails the synth:** a finding of a rule that isn't on the accepted list, and any IAM wildcard
  or managed policy that isn't one of the reviewed ones, where it was reviewed. A new `Resource: "*"`, a
  new managed policy, or an accepted finding showing up on another resource is a new finding, except
  inside the library-owned constructs above. A `REVIEWED_IAM` path that matches no resource fails too
  (cdk-nag throws on a suppression path that matches nothing), so the list cannot go stale unnoticed. A
  finding id names the resource pattern, not the action, so the agent stack keeps each unscoped `"*"`
  statement in a policy of its own, holding nothing else: `RuntimeUnscopedActions` (the X-Ray tracing
  actions, `cloudwatch:PutMetricData` conditioned on the `bedrock-agentcore` namespace,
  `ecr:GetAuthorizationToken`), `MemoryControlPlane` (the Memory custom resource depends on it) and
  `FindAgentRuntime` (`ListAgentRuntimes`, attached to the worker's and the handler's roles). A `"*"`
  added to one of those roles' default policies is a new finding. The Runtime role's image pull is an
  explicit `PullAgentImage` statement on the agent image's repository. Outside the library-owned
  constructs, the one other accepted `Resource::*` is `ecr:GetAuthorizationToken` in the legacy application's
  ECS task execution role's default policy, which CDK writes.
- `infra/test/nag.test.ts` runs the same rules offline: zero errors per stack, and "a new wildcard on a
  role whose wildcards were reviewed still fails the synth" (an `s3:GetObject` on `"*"` added to the
  worker's role).
- `cdk-nag` is an `infra` dependency, pinned to `2.38.2`: v3 removed `NagSuppressions`.
- **How `npm run checks` runs it.** It invokes the CDK CLI from `infra/` and writes
  `out/cdk-nag/synth`, so it loads the same `cdk.json` context as deploy. `JEST_WORKER_ID` makes
  `lib/bundling.ts` skip its containerised install, keeping this synth hermetic: no AWS credentials,
  container runtime or network. It then reads each `<stack>.metadata.json` in the cloud assembly,
  where the CDK CLI records errors that would fail a deploy. cfn-lint and checkov read the same
  templates.

### The tooling is isolated from shippable code

The quality runner's dev dependencies live in the **root** `package.json` and a **tool-only** root
`pyproject.toml`:

- No workspace depends on them, so nothing the deploy path resolves can reach them. (cdk-nag is not
  among them: it is an `infra` dependency, because the CDK app runs it.)
- The root `pyproject.toml` has **no `[project]` and no `[build-system]` table**. It therefore
  cannot be installed, built into a wheel, or declared as a dependency — it is purely configuration
  that ruff and bandit discover by walking up from the files they analyse.
- No deployment artifact is built from the repo root. Lambda assets are per-handler directories
  (`bundling.ts` installs each directory's hash-locked `requirements.lock` and copies its non-test
  `*.py`; the interceptor's plain asset excludes `*.md`), the agent image installs its committed
  hash-locked production graph and copies only `app/`, the legacy image additionally copies the
  hash-checked AWS RDS CA bundle under `certs/`, and the S3 site assets are
  `frontends/assist/dist` and `frontends/legacy-console/dist`. A root-level dev manifest cannot enter
  any of them.

### Updating Python locks

The service `pyproject.toml` files and each `requirements.txt` hold the direct pins. Regenerate every
transitive lock after changing one of those pins:

```bash
(cd services/agent && uv lock --upgrade && uv export --locked --no-dev --no-emit-project \
  --format requirements.txt --no-header --output-file requirements.lock)
(cd services/legacy-app && uv lock --upgrade && uv export --locked --no-dev --no-emit-project \
  --format requirements.txt --no-header --output-file requirements.lock)
uv pip compile scripts/requirements.txt --upgrade --universal --generate-hashes --no-header \
  --output-file scripts/requirements.lock
for dir in infra/lambdas/deployment/agentcore_memory \
  infra/lambdas/runtime/answer_socket infra/lambdas/runtime/invoke_api; do
  uv pip compile "$dir/requirements.txt" --upgrade --generate-hashes --no-header \
    --python-version 3.14 --python-platform x86_64-manylinux_2_28 --only-binary=:all: \
    --output-file "$dir/requirements.lock"
done
```

The image Dockerfiles install the service locks with `--require-hashes`. The Lambda bundler does the
same for its target-platform locks. The Python base image and bundling image share one pinned
multi-architecture digest; update all three references together.

## What runs

| Area                 | Checks                                                                                                                                                                                                                 |
| -------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| JS/TS format         | Prettier (`--check`, or `--write` under `--fix`) — `.prettierrc.json`, `.prettierignore`                                                                                                                               |
| JS/TS lint + SAST    | ESLint flat config (`eslint.config.mjs`): `@eslint/js` recommended + typescript-eslint recommended (untyped) + `eslint-plugin-security` + `eslint-plugin-react-hooks` on both SPAs, with `eslint-config-prettier` last |
| Type safety          | `tsc --noEmit` for `infra`, `frontends/assist` and `frontends/legacy-console`                                                                                                                                          |
| Python lint + format | `ruff check` and `ruff format`                                                                                                                                                                                         |
| Python SAST          | `bandit` per source root: `services/agent/app`, `services/legacy-app/app`, `infra/lambdas`, `scripts`                                                                                                                  |
| Self-test            | `infra/lambdas/tests/test_agentcore_interceptor.py` and `scripts/tests` (the interceptor and the spec normalizer) — pure logic, no credentials. The other suites above are not run here                                |
| Dependencies         | `npm audit`; `pip-audit --no-deps` over the complete hash-locked Python runtime/script graphs                                                                                                                          |
| Cross-language SAST  | `semgrep --config p/security-audit`                                                                                                                                                                                    |
| IaC                  | `cdk-nag` AwsSolutionsChecks from the CDK app's own synth, then `cfn-lint` and `checkov` over the synthesized templates                                                                                                |

`tsc --noEmit` is the **real** type gate: ESLint runs deliberately untyped (no `projectService`),
which is several times faster but means it cannot catch type errors. The infra jest suite doesn't
type-check either: `infra/tsconfig.json` sets `isolatedModules`, as the CDK app template does, so
ts-jest transpiles each file on its own. `npm run build` (`tsc`) type-checks `infra`, tests included.

### pylint is configured but not run here

`npm run checks` does not run pylint: ruff owns Python lint and format, bandit owns Python SAST,
and a third linter in the quality runner would report the same findings under a third set of rule IDs.
Editors run it anyway, though, and against this tree its defaults produced findings in the high
hundreds — so the root `pyproject.toml` carries a `[tool.pylint]` block that records the decisions
this repo has already made, and each entry says why. In short:

- **Test code is excluded**, for the reason `[tool.bandit]` excludes it: pytest's conventions
  (fixtures shadowing names, fakes mirroring boto3's PascalCase arguments, reaching into the
  module under test) collide with pylint's defaults by construction. The suites are the gate on
  test code.
- **`init-hook` puts the sibling-import directories on `sys.path`**, which is where they are at
  run time: a Lambda asset directory is its handler's own directory, and the step scripts prepend
  `scripts/verify` before importing `_demo_env`. `source-roots` does **not** do this — it decides
  package namespaces, not import resolution.
- **`ignore-paths` patterns must not end in `\.py`**, because pylint matches them against the
  path with the extension removed, and they need a bare-filename form too, because an editor
  hands pylint one file rather than a directory. Both were found by testing, not by reading.
- **What is switched off** is either owned by another tool (`line-too-long`, by `ruff format`,
  exactly as `E501` is), a pattern this repo uses deliberately and explains at the point of use
  (`import-outside-toplevel`, `broad-exception-caught`, `global-statement`), or a shape heuristic
  (`too-many-*`). Nothing in the error category is switched off: a genuine bug still reports.

### Optional tools

The baseline installs itself from the root and per-package manifests (`npm install`, plus ruff from
either `PATH` or one of the project virtualenvs). The heavier scanners are auto-detected and
**skipped with a note when missing** — a missing tool never fails the run:

```bash
pipx install ruff
pipx install 'bandit[toml]'   # the [toml] extra is REQUIRED to read pyproject.toml
pipx install pip-audit
pipx install semgrep
pipx install cfn-lint
pipx install checkov
```

`pip install --user <tool>` works equally well. Tool lookup checks `PATH` first, then
`.venv-infra/bin`, `services/agent/.venv/bin` and `services/legacy-app/.venv/bin`, so tools installed
only inside a project virtualenv are still found.

## Design notes and gotchas

Things that are non-obvious and will bite anyone editing this quality runner:

- **ESLint must be invoked as `eslint --no-config-lookup -c eslint.config.mjs .`** — this is load
  bearing, not stylistic. ESLint 10 resolves configuration _per directory_, so a bare `eslint .`
  from the repo root hands `infra/**` to `infra/eslint.config.mjs` and each SPA to its own config,
  and the root config never applies. The security rules would report nothing while still appearing
  to run. It also fails every `.ts` file with `No tsconfigRootDir was set` (four candidate tsconfig
  roots exist and the per-workspace configs do not set one).
- **New JS config files must be `.mjs`.** `.gitignore` ignores `*.js` wholesale, with only
  `jest.config.js` excepted, so an `eslint.config.js` would be silently untracked.
- **Per-workspace ESLint configs are intentionally untouched.** `npm run lint -w infra`,
  `-w @orderdesk/assist-frontend` and `-w @orderdesk/legacy-console` keep using their own configs;
  the root config is the quality runner's repo-wide pass.
- **ruff config is deliberately split.** `services/agent` and `services/legacy-app` keep their own
  `[tool.ruff]` (`select = ["E","F","I","B","UP"]`); the root `pyproject.toml` configures everything
  with no packaging metadata of its own (`infra/lambdas`, `scripts`) with the wider
  `["E","F","W","I","B","UP","SIM"]`. The service manifests define their uv locks and
  exported production requirements, so they stay package-specific. To unify, add `"W"` and `"SIM"` to both service files — a
  one-line, reversible change.
- **Security rules are kept out of ruff on purpose.** `bandit` owns Python SAST; enabling ruff's
  `"S"` rules would report the same findings twice under two different IDs.
- **`E501` is ignored because `ruff format` owns line length** — the standard formatter-plus-linter
  pairing. E501 still fires with a formatter enabled, because the formatter deliberately will not wrap
  a long comment or string literal, and E501 has no autofix. `line-length = 100` (matching both
  services) still governs how `ruff format` wraps code.
- **bandit excludes test files by pattern, not path.** bandit fnmatches `exclude_dirs` against the
  whole path, so a bare `./tests` matches only a top-level directory. `*/tests` + `*test_*.py` is
  what actually catches `infra/lambdas/tests/` and the test modules co-located inside Lambda asset
  directories. B101 (`assert_used`) stays **active** for non-test code, where `assert` really is a
  problem (stripped under `python -O`).
- **cdk-nag and checkov suppressions are explicit lists, each entry with its reason**, in
  `infra/lib/nag.ts` and `.checkov.yaml`, and they differ in reach. cdk-nag's are scoped as the section
  above describes: resources `aws-cdk-lib` synthesizes on our behalf per construct (matched on
  `node.path` patterns rather than literal paths, because two of those paths embed a CDK-generated hash
  that changes across CDK upgrades), IAM per resource and per finding, and **demo-scope acceptance**
  (rules that demand production operational hardening on a stack that exists for one session and is
  then destroyed) per stack. checkov's `skip-check` is per check, across every synthesized template
  (CMK encryption, Lambda DLQs, concurrency caps and VPC placement, access logging, the TLS floor, WAF,
  versioning, PITR, RDS IAM auth and enhanced monitoring, and `CKV_AWS_111` for IAM writes without
  constraints): a listed check reports nothing anywhere, and a check not listed still reports. So a new
  IAM wildcard is caught by cdk-nag's per-resource gate, not by checkov. A production deployment should
  work through both lists rather than inherit them.
- **One of those acceptances was verified, not assumed.** `AwsSolutions-ECS2` (and its checkov
  equivalents) flag environment variables on the legacy application task definition; the synthesized
  template has every credential (`DB_HOST`, `DB_PORT`, `DB_USER`, `DB_PASSWORD`) arriving through the
  ECS `Secrets` mechanism from Secrets Manager, with only non-secret config as plain environment
  entries.
- **cfn-lint relaxes exactly one rule**, because of the generated-template context: `W3005` (redundant
  `DependsOn`, which CDK emits by design). Every other rule runs, including `W3037` (invalid IAM action),
  so an action typo in a policy is reported. If a newly granted `bedrock-agentcore` action is missing
  from cfn-lint's bundled IAM list, W3037 fires on it — check the action against the service
  authorization reference before relaxing anything, and relax it by exception rather than by rule.
- **Both frontends' `dist/` must exist for synth**, because each frontend stack deploys its
  workspace's `dist/` as an S3 asset. On a fresh clone the quality runner creates a placeholder
  `index.html` in each empty one and notes it in the summary; asset contents do not affect the
  templates. Run `npm run build` for the real bundles.
- **`npm audit` is inherently root-level.** The workspaces share one root lockfile, so a per-package
  audit would filter that same lockfile rather than produce an independent result.

## Accepted findings

`out/SUMMARY.md` is always the current truth. These are accepted on purpose:

- **Suppressed in place, with the reason at the line**, because the code is correct as written:
  `app.run(host="0.0.0.0")` in `services/agent/app/runtime.py` (the container must bind all interfaces
  to be reachable by AgentCore Runtime; Semgrep's `avoid_app_run_with_bad_host` and Bandit B104), and
  in `scripts/steps/normalize_openapi.py` the `urlopen` of the app's own infrastructure-supplied spec
  URL (B310) and `_DEFAULT_OUT = "/tmp/orderdesk-openapi.json"` (B108).
  That path is fixed on purpose: in the session you paste exactly that file into the AgentCore
  console (Step 2b), and `tempfile.gettempdir()` would yield `/var/folders/<random>/T/...` on macOS.
- **All three CloudFront distributions use AWS's default `cloudfront.net` certificate**, whose viewer
  policy accepts TLSv1 because the demo has no owned domain. The CDK does not claim an ineffective
  higher minimum. The legacy console's business API bearer tokens traverse its same-origin behavior
  and the legacy application's CloudFront VPC-origin distribution before FastAPI validates them; the
  Assist API uses API Gateway's managed endpoint. Raising the CloudFront viewer floor requires owned
  domains and certificates. The cross-stack reference mode is explicitly `strong`, and the ECS service
  keeps 100% of its desired tasks healthy during deployment.
