#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Read-only, stage-aware health check for the MAM336 live-coding session.

Run at any point from the repository root:

    services/agent/.venv/bin/python scripts/session/check_livecoding.py

The checker reads CloudFormation, AgentCore, and Lambda control-plane state. It never invokes the
agent or Gateway, mints a token, changes a setting, or creates/deletes a resource. Presentation-only
beats leave no cloud marker, so the reported stage is deliberately a range between durable resources.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import boto3
from botocore.exceptions import ClientError

REGION = os.environ.get("AWS_REGION") or "us-west-2"
APP_NAME = os.environ.get("ORDERDESK_APP_NAME") or "orderdesk"
MODEL_ID = os.environ.get("MODEL_ID") or "us.anthropic.claude-sonnet-4-6"
TARGET_NAME = f"{APP_NAME}-api-target"
RUNTIME_NAME = f"{APP_NAME}_runtime"

STACKS = (
    "orderdesk-network",
    "orderdesk-data",
    "orderdesk-auth",
    "orderdesk-legacy-app",
    "orderdesk-agentcore",
    "orderdesk-assist-frontend",
    "orderdesk-legacy-frontend",
)
READY_STACKS = {"CREATE_COMPLETE", "UPDATE_COMPLETE"}
HTTP_METHODS = {"get", "put", "post", "delete", "options", "head", "patch", "trace"}
EXPECTED_OPERATIONS = {
    "get_orders",
    "get_orders_shipment",
    "get_tickets",
    "post_orders_refunds",
}

OUTPUTS = {
    "orderdesk-auth": ("UserPoolId", "UserPoolClientId"),
    "orderdesk-legacy-app": (
        "LegacyApplicationUrl",
        "LegacyApplicationOpenApiUrl",
    ),
    "orderdesk-agentcore": (
        "GatewayRoleArn",
        "InterceptorArn",
        "AgentRuntimeRoleArn",
        "AgentImageUri",
        "MemoryId",
        "InvokeApiUrl",
        "InvokeWorkerFunctionName",
    ),
    "orderdesk-assist-frontend": ("AssistUrl",),
    "orderdesk-legacy-frontend": ("LegacyConsoleUrl",),
}

ENV_TO_OUTPUT = {
    "USER_POOL_ID": ("orderdesk-auth", "UserPoolId"),
    "CLIENT_ID": ("orderdesk-auth", "UserPoolClientId"),
    "LEGACY_APPLICATION_URL": ("orderdesk-legacy-app", "LegacyApplicationUrl"),
    "LEGACY_APPLICATION_OPENAPI_URL": (
        "orderdesk-legacy-app",
        "LegacyApplicationOpenApiUrl",
    ),
    "GATEWAY_ROLE_ARN": ("orderdesk-agentcore", "GatewayRoleArn"),
    "INTERCEPTOR_ARN": ("orderdesk-agentcore", "InterceptorArn"),
    "RUNTIME_ROLE_ARN": ("orderdesk-agentcore", "AgentRuntimeRoleArn"),
    "AGENT_IMAGE_URI": ("orderdesk-agentcore", "AgentImageUri"),
    "MEMORY_ID": ("orderdesk-agentcore", "MemoryId"),
    "INVOKE_API_URL": ("orderdesk-agentcore", "InvokeApiUrl"),
    "INVOKE_WORKER_FN": ("orderdesk-agentcore", "InvokeWorkerFunctionName"),
    "ASSIST_URL": ("orderdesk-assist-frontend", "AssistUrl"),
    "LEGACY_CONSOLE_URL": ("orderdesk-legacy-frontend", "LegacyConsoleUrl"),
}


@dataclass
class Report:
    """Collected display state and actionable findings."""

    fixes: list[str] = field(default_factory=list)
    waits: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    inspection_errors: list[str] = field(default_factory=list)
    states: dict[str, str] = field(default_factory=dict)

    def fix(self, component: str, problem: str, hint: str) -> None:
        self.fixes.append(f"{component}: {problem} -> {hint}")

    def wait(self, component: str, detail: str) -> None:
        self.waits.append(f"{component}: {detail}")

    def inspect_error(self, component: str, exc: Exception) -> None:
        if isinstance(exc, ClientError):
            detail = exc.response.get("Error", {}).get("Code", type(exc).__name__)
        else:
            detail = type(exc).__name__
        self.inspection_errors.append(f"{component}: {detail}")


@dataclass
class Snapshot:
    """The small subset of live state needed by the on-stage checker."""

    account_id: str | None = None
    stacks: dict[str, dict[str, Any]] = field(default_factory=dict)
    outputs: dict[str, dict[str, str]] = field(default_factory=dict)
    gateway: dict[str, Any] | None = None
    targets: list[dict[str, Any]] = field(default_factory=list)
    runtime: dict[str, Any] | None = None
    memory: dict[str, Any] | None = None
    worker_concurrency: int | None = None
    gateway_names: list[str] = field(default_factory=list)
    target_names: list[str] = field(default_factory=list)
    runtime_names: list[str] = field(default_factory=list)


def _client(service: str):
    return boto3.client(service, region_name=REGION)


def _paginate(fn: Callable[..., dict[str, Any]], key: str, **kwargs: Any) -> Iterable[dict]:
    while True:
        response = fn(**kwargs)
        yield from response.get(key, [])
        token = response.get("nextToken")
        if not token:
            return
        kwargs["nextToken"] = token


def _not_found(exc: ClientError) -> bool:
    return exc.response.get("Error", {}).get("Code") in {
        "ValidationError",
        "ResourceNotFoundException",
    }


def _outputs(stack: dict[str, Any]) -> dict[str, str]:
    return {item["OutputKey"]: item.get("OutputValue", "") for item in stack.get("Outputs", [])}


def _one_named(
    summaries: list[dict[str, Any]], name_key: str, name: str, component: str, report: Report
) -> dict[str, Any] | None:
    matches = [item for item in summaries if item.get(name_key) == name]
    if len(matches) > 1:
        report.fix(
            component,
            f"{len(matches)} resources named {name}",
            "run scripts/session/rearm_livecoding.sh before the talk",
        )
    return matches[0] if len(matches) == 1 else None


def collect(report: Report) -> Snapshot:
    """Collect live state with read-only API calls, continuing after independent failures."""
    snapshot = Snapshot()
    try:
        snapshot.account_id = _client("sts").get_caller_identity().get("Account")
        report.states["account"] = snapshot.account_id or "unknown"
    except Exception as exc:  # noqa: BLE001
        report.inspect_error("account", exc)

    cfn = _client("cloudformation")
    for name in STACKS:
        try:
            response = cfn.describe_stacks(StackName=name)
            stack = response["Stacks"][0]
            snapshot.stacks[name] = stack
            snapshot.outputs[name] = _outputs(stack)
        except ClientError as exc:
            if not _not_found(exc):
                report.inspect_error(name, exc)
        except Exception as exc:  # noqa: BLE001 - report all inaccessible components together
            report.inspect_error(name, exc)

    control = _client("bedrock-agentcore-control")
    try:
        gateways = list(_paginate(control.list_gateways, "items"))
        snapshot.gateway_names = [str(item.get("name", "")) for item in gateways]
        summary = _one_named(gateways, "name", "orderdesk-gateway", "gateway", report)
        if summary:
            snapshot.gateway = control.get_gateway(gatewayIdentifier=summary["gatewayId"])
            try:
                target_summaries = list(
                    _paginate(
                        control.list_gateway_targets,
                        "items",
                        gatewayIdentifier=summary["gatewayId"],
                    )
                )
                snapshot.target_names = [str(item.get("name", "")) for item in target_summaries]
                matching = [item for item in target_summaries if item.get("name") == TARGET_NAME]
                if len(matching) > 1:
                    report.fix(
                        "target",
                        f"{len(matching)} targets named {TARGET_NAME}",
                        "recreate the Gateway with the documented fallback",
                    )
                for item in matching:
                    snapshot.targets.append(
                        control.get_gateway_target(
                            gatewayIdentifier=summary["gatewayId"], targetId=item["targetId"]
                        )
                    )
            except Exception as exc:  # noqa: BLE001
                report.inspect_error("target", exc)
    except Exception as exc:  # noqa: BLE001
        report.inspect_error("gateway", exc)

    try:
        runtimes = list(_paginate(control.list_agent_runtimes, "agentRuntimes"))
        snapshot.runtime_names = [str(item.get("agentRuntimeName", "")) for item in runtimes]
        summary = _one_named(runtimes, "agentRuntimeName", RUNTIME_NAME, "runtime", report)
        if summary:
            snapshot.runtime = control.get_agent_runtime(agentRuntimeId=summary["agentRuntimeId"])
    except Exception as exc:  # noqa: BLE001
        report.inspect_error("runtime", exc)

    memory_id = snapshot.outputs.get("orderdesk-agentcore", {}).get("MemoryId")
    if memory_id:
        try:
            snapshot.memory = control.get_memory(memoryId=memory_id).get("memory")
        except Exception as exc:  # noqa: BLE001
            report.inspect_error("memory", exc)

    worker = snapshot.outputs.get("orderdesk-agentcore", {}).get("InvokeWorkerFunctionName")
    if worker:
        try:
            response = _client("lambda").get_function_concurrency(FunctionName=worker)
            snapshot.worker_concurrency = response.get("ReservedConcurrentExecutions")
        except Exception as exc:  # noqa: BLE001
            report.inspect_error("worker", exc)
    return snapshot


def _role_name(arn: str | None) -> str:
    return (arn or "missing").rsplit("/", 1)[-1]


def validate_stacks(snapshot: Snapshot, report: Report) -> bool:
    ready = 0
    for name in STACKS:
        stack = snapshot.stacks.get(name)
        if not stack:
            continue
        status = stack.get("StackStatus", "UNKNOWN")
        if status in READY_STACKS:
            ready += 1
        elif status.endswith("_IN_PROGRESS"):
            report.wait(name, status)
        else:
            report.fix(name, status, "inspect CloudFormation events off-stage")

        if status in READY_STACKS:
            for key in OUTPUTS.get(name, ()):
                if not snapshot.outputs.get(name, {}).get(key):
                    report.fix(name, f"missing output {key}", "repair npm run deploy off-stage")

    report.states["stacks"] = f"{ready}/{len(STACKS)}"
    if ready < len(STACKS) and not report.waits and not report.inspection_errors:
        report.wait("prep", f"{len(STACKS) - ready} stack(s) not deployed; run npm run deploy")
    return ready == len(STACKS)


def validate_values(snapshot: Snapshot, report: Report, stacks_ready: bool) -> None:
    for env_name in ("GATEWAY_ROLE_ARN", "INTERCEPTOR_ARN", "RUNTIME_ROLE_ARN"):
        arn = os.environ.get(env_name, "")
        parts = arn.split(":")
        if snapshot.account_id and len(parts) > 4 and parts[4] != snapshot.account_id:
            report.fix(
                "credentials",
                f"account {snapshot.account_id} does not match ${env_name}",
                "refresh credentials for the demo account and rerun",
            )
    if not stacks_ready:
        return
    # The session deliberately writes this user-owned values sheet; this read-only check never opens it.
    if not Path("/tmp/oc.env").exists():  # nosec B108
        report.notes.append(
            "values: run scripts/session/capture_values.sh, then source /tmp/oc.env"
        )
    for env_name, (stack_name, output_name) in ENV_TO_OUTPUT.items():
        current = os.environ.get(env_name)
        expected = snapshot.outputs.get(stack_name, {}).get(output_name)
        if current is not None and expected and current != expected:
            report.fix(
                "values",
                f"${env_name} is stale",
                "run scripts/session/capture_values.sh and source /tmp/oc.env",
            )
    expected_discovery = _discovery_url(snapshot)
    if (
        os.environ.get("DISCOVERY_URL")
        and expected_discovery
        and os.environ["DISCOVERY_URL"] != expected_discovery
    ):
        report.fix(
            "values",
            "$DISCOVERY_URL is stale",
            "run scripts/session/capture_values.sh and source /tmp/oc.env",
        )


def _discovery_url(snapshot: Snapshot) -> str | None:
    pool = snapshot.outputs.get("orderdesk-auth", {}).get("UserPoolId")
    return (
        f"https://cognito-idp.{REGION}.amazonaws.com/{pool}/.well-known/openid-configuration"
        if pool
        else None
    )


def validate_memory(snapshot: Snapshot, report: Report) -> bool:
    memory = snapshot.memory
    if not memory:
        report.states["memory"] = "—"
        return False
    status = memory.get("status", "UNKNOWN")
    report.states["memory"] = status
    if status in {"CREATING", "UPDATING"}:
        report.wait("memory", status)
        return False
    if status != "ACTIVE":
        report.fix("memory", status, "inspect the orderdesk-agentcore stack off-stage")
        return False

    valid = True
    expected_id = snapshot.outputs.get("orderdesk-agentcore", {}).get("MemoryId")
    checks = (
        (memory.get("id") == expected_id, "wrong Memory id"),
        (memory.get("name") == "orderdesk_memory", "name is not orderdesk_memory"),
        (memory.get("eventExpiryDuration") == 30, "event expiry is not 30 days"),
        (not memory.get("memoryExecutionRoleArn"), "unexpected execution role"),
    )
    for ok, problem in checks:
        if not ok:
            valid = False
            report.fix("memory", problem, "repair the stack-owned Memory off-stage")

    strategies = [s for s in memory.get("strategies", []) if s.get("name") == "support_semantic"]
    if len(strategies) != 1:
        valid = False
        report.fix(
            "memory", "support_semantic strategy missing/duplicated", "repair Memory off-stage"
        )
    else:
        strategy = strategies[0]
        expected = (
            strategy.get("type") == "SEMANTIC"
            and strategy.get("status") == "ACTIVE"
            and strategy.get("namespaceTemplates") == ["support/{actorId}/"]
        )
        if not expected:
            valid = False
            report.fix(
                "memory",
                "semantic strategy type/status/namespace differs",
                "repair Memory off-stage",
            )
    return valid


def _function_name(arn: str | None) -> str:
    return (arn or "missing").rsplit(":", 1)[-1]


def _validate_interceptors(
    configs: list[dict[str, Any]], expected_arn: str, report: Report
) -> bool:
    """Check the interceptor wiring, reporting each kind of mismatch on its own.

    Accepted: the expected Lambda at both REQUEST and RESPONSE (one combined entry or one entry
    per point), each point exactly once, and passRequestHeaders true wherever REQUEST is
    intercepted. The RESPONSE handler ignores request headers, so its flag may be either value.
    """
    if not configs:
        report.fix(
            "gateway.interceptor",
            "no interceptor configured",
            "recreate with the interceptor at REQUEST and RESPONSE",
        )
        return False

    valid = True
    for config in configs:
        arn = config.get("interceptor", {}).get("lambda", {}).get("arn")
        if arn != expected_arn:
            valid = False
            points = "+".join(config.get("interceptionPoints", [])) or "no points"
            report.fix(
                "gateway.interceptor",
                f"{points} uses {_function_name(arn)}",
                f"recreate with {_function_name(expected_arn)}",
            )

    points = [p for c in configs for p in c.get("interceptionPoints", [])]
    if sorted(points) != ["REQUEST", "RESPONSE"]:
        valid = False
        report.fix(
            "gateway.points",
            f"points={points}",
            "recreate with REQUEST and RESPONSE, each once",
        )

    for config in configs:
        if "REQUEST" in config.get("interceptionPoints", []) and (
            config.get("inputConfiguration", {}).get("passRequestHeaders") is not True
        ):
            valid = False
            report.fix(
                "gateway.headers",
                "REQUEST interceptor does not receive request headers",
                "recreate with Pass request headers True on REQUEST",
            )
    return valid


def validate_gateway(snapshot: Snapshot, report: Report) -> bool:
    gateway = snapshot.gateway
    if not gateway:
        report.states["gateway"] = "—"
        near = sorted(name for name in snapshot.gateway_names if name.startswith("orderdesk"))
        if near:
            report.fix(
                "gateway.name",
                f"expected orderdesk-gateway; found {near}",
                "recreate with the documented name",
            )
        return False
    status = gateway.get("status", "UNKNOWN")
    report.states["gateway"] = status
    if status in {"CREATING", "UPDATING"}:
        report.wait("gateway", status)
        return False
    if status != "READY":
        reason = "; ".join(gateway.get("statusReasons", []))[:100]
        report.fix(
            "gateway", f"{status} {reason}".strip(), "recreate with scripts/steps/create_gateway.sh"
        )
        return False

    valid = True
    outputs = snapshot.outputs.get("orderdesk-agentcore", {})
    expected_role = outputs.get("GatewayRoleArn")
    if gateway.get("roleArn") != expected_role:
        valid = False
        report.fix(
            "gateway.role",
            f"selected {_role_name(gateway.get('roleArn'))}",
            f"recreate with {_role_name(expected_role)}",
        )
    if gateway.get("protocolType") != "MCP":
        valid = False
        report.fix("gateway.protocol", str(gateway.get("protocolType")), "choose MCP")
    protocol = gateway.get("protocolConfiguration", {}).get("mcp", {})
    versions = protocol.get("supportedVersions", [])
    if "2025-11-25" not in versions:
        valid = False
        report.fix(
            "gateway.versions",
            str(versions),
            "recreate with MCP version 2025-11-25",
        )
    if protocol.get("streamingConfiguration", {}).get("enableResponseStreaming", False):
        valid = False
        report.fix("gateway.streaming", "enabled", "leave Response streaming off")
    if protocol.get("sessionConfiguration"):
        valid = False
        report.fix("gateway.sessions", "enabled", "leave Sessions at the disabled default")
    if protocol.get("searchType"):
        valid = False
        report.fix("gateway.search", "enabled", "leave Semantic search off")

    auth = gateway.get("authorizerConfiguration", {}).get("customJWTAuthorizer", {})
    expected_client = snapshot.outputs.get("orderdesk-auth", {}).get("UserPoolClientId")
    if gateway.get("authorizerType") != "CUSTOM_JWT":
        valid = False
        report.fix(
            "gateway.auth", str(gateway.get("authorizerType")), "choose JWT with existing IdP"
        )
    if auth.get("discoveryUrl") != _discovery_url(snapshot):
        valid = False
        report.fix("gateway.auth", "wrong discovery URL", "use $DISCOVERY_URL")
    if auth.get("allowedClients") != [expected_client]:
        valid = False
        report.fix("gateway.auth", "wrong allowed clients", "use only $CLIENT_ID")
    if gateway.get("exceptionLevel") != "DEBUG":
        valid = False
        report.fix(
            "gateway.debug", str(gateway.get("exceptionLevel")), "enable Exception-level debugging"
        )

    configs = gateway.get("interceptorConfigurations", [])
    expected_arn = outputs.get("InterceptorArn", "")
    if not _validate_interceptors(configs, expected_arn, report):
        valid = False
    return valid


def _operation_ids(spec: dict[str, Any]) -> set[str]:
    found = set()
    for item in spec.get("paths", {}).values():
        if not isinstance(item, dict):
            continue
        for method, operation in item.items():
            if method.lower() in HTTP_METHODS and isinstance(operation, dict):
                operation_id = operation.get("operationId")
                if isinstance(operation_id, str):
                    found.add(operation_id)
    return found


def validate_target(snapshot: Snapshot, report: Report, gateway_valid: bool) -> bool:
    if not snapshot.targets:
        report.states["target"] = "—"
        if snapshot.gateway and gateway_valid:
            if snapshot.target_names:
                report.fix(
                    "target.name",
                    f"expected {TARGET_NAME}; found {sorted(snapshot.target_names)}",
                    "recreate the Gateway/target with the documented name",
                )
            else:
                report.wait("target", "not created; finish Step 2c or run add_openapi_target.sh")
        return False
    target = snapshot.targets[0]
    status = target.get("status", "UNKNOWN")
    report.states["target"] = status
    if status in {"CREATING", "UPDATING", "SYNCHRONIZING"}:
        report.wait("target", status)
        return False
    if status != "READY":
        report.fix("target", status, "recreate from /tmp/orderdesk-openapi.json")
        return False

    valid = True
    schema = target.get("targetConfiguration", {}).get("mcp", {}).get("openApiSchema", {})
    inline = schema.get("inlinePayload")
    if not isinstance(inline, str):
        valid = False
        report.fix("target.type", "not an inline OpenAPI target", "use REST API -> inline OpenAPI")
    else:
        try:
            spec = json.loads(inline)
        except json.JSONDecodeError:
            valid = False
            report.fix("target.spec", "invalid JSON", "recreate from the normalizer output")
        else:
            expected_application_url = snapshot.outputs.get("orderdesk-legacy-app", {}).get(
                "LegacyApplicationUrl", ""
            )
            if spec.get("servers") != [{"url": expected_application_url}]:
                valid = False
                report.fix(
                    "target.server", "wrong legacy URL", "rerun normalize_openapi.py and recreate"
                )
            operations = _operation_ids(spec)
            if operations != EXPECTED_OPERATIONS:
                valid = False
                missing = sorted(EXPECTED_OPERATIONS - operations)
                extra = sorted(operations - EXPECTED_OPERATIONS)
                report.fix(
                    "target.tools",
                    f"missing={missing or '-'} extra={extra or '-'}",
                    "recreate from /tmp/orderdesk-openapi.json",
                )
    if target.get("credentialProviderConfigurations"):
        valid = False
        report.fix("target.auth", "outbound credential configured", "choose No authorization")
    return valid


def validate_runtime(
    snapshot: Snapshot, report: Report, gateway_valid: bool, target_valid: bool
) -> bool:
    runtime = snapshot.runtime
    if not runtime:
        report.states["runtime"] = "—"
        near = sorted(name for name in snapshot.runtime_names if name.startswith("orderdesk"))
        if near:
            report.fix(
                "runtime.name",
                f"expected {RUNTIME_NAME}; found {near}",
                "delete the misnamed Runtime and recreate with scripts/steps/create_runtime.sh",
            )
        return False
    status = runtime.get("status", "UNKNOWN")
    report.states["runtime"] = status
    if status in {"CREATING", "UPDATING"}:
        report.wait("runtime", status)
        return False
    if status != "READY":
        report.fix("runtime", status, "delete it and recreate with scripts/steps/create_runtime.sh")
        return False

    valid = True
    outputs = snapshot.outputs.get("orderdesk-agentcore", {})
    expected_role = outputs.get("AgentRuntimeRoleArn")
    if runtime.get("roleArn") != expected_role:
        valid = False
        report.fix(
            "runtime.role",
            f"selected {_role_name(runtime.get('roleArn'))}",
            f"recreate with {_role_name(expected_role)}",
        )
    image = (
        runtime.get("agentRuntimeArtifact", {})
        .get("containerConfiguration", {})
        .get("containerUri")
    )
    if image != outputs.get("AgentImageUri"):
        valid = False
        report.fix("runtime.image", "not the current stack image", "recreate with $AGENT_IMAGE_URI")
    if runtime.get("networkConfiguration", {}).get("networkMode") != "PUBLIC":
        valid = False
        report.fix("runtime.network", "not Public", "choose Security -> Public")
    if runtime.get("protocolConfiguration", {}).get("serverProtocol") != "HTTP":
        valid = False
        report.fix("runtime.protocol", "not HTTP", "choose Protocol -> HTTP")
    if runtime.get("authorizerConfiguration"):
        valid = False
        report.fix("runtime.auth", "custom JWT configured", "choose IAM permissions")
    if runtime.get("requestHeaderConfiguration"):
        valid = False
        report.fix("runtime.headers", "request passthrough configured", "leave it unset")
    platform = runtime.get("platformVersion")
    if platform not in (None, "V1"):
        valid = False
        report.fix("runtime.platform", str(platform), "choose V1")

    agentcore_gateway_mcp_url = snapshot.gateway.get("gatewayUrl") if snapshot.gateway else None
    expected_env = {
        "AGENTCORE_GATEWAY_MCP_URL": agentcore_gateway_mcp_url,
        "MODEL_ID": MODEL_ID,
        "MEMORY_ID": outputs.get("MemoryId"),
    }
    actual_env = runtime.get("environmentVariables", {})
    for key, value in expected_env.items():
        if actual_env.get(key) != value:
            valid = False
            report.fix("runtime.env", f"{key} is wrong/missing", f"set {key} from the values sheet")
    if runtime and not (gateway_valid and target_valid):
        valid = False
        report.fix(
            "runtime", "exists without a valid Gateway/target", "switch to the prepared environment"
        )
    return valid


def validate_worker(snapshot: Snapshot, report: Report) -> bool:
    if "InvokeWorkerFunctionName" not in snapshot.outputs.get("orderdesk-agentcore", {}):
        report.states["worker"] = "—"
        return False
    if snapshot.worker_concurrency == 0:
        report.states["worker"] = "OFF"
        report.fix(
            "worker",
            "reserved concurrency is 0 (kill switch on)",
            "confirm it was not intentional, then re-enable before go-live",
        )
        return False
    report.states["worker"] = "ON"
    return True


def _stage(
    snapshot: Snapshot,
    stacks_ready: bool,
    memory_valid: bool,
    gateway_valid: bool,
    target_valid: bool,
    runtime_valid: bool,
    report: Report,
) -> str:
    if not stacks_ready or not memory_valid:
        return "Prep / deploy"
    if report.fixes:
        if snapshot.runtime and not runtime_valid:
            return "BLOCKED at Step 4 / go-live"
        if snapshot.gateway and not (gateway_valid and target_valid):
            return "BLOCKED at Step 2c"
        return "BLOCKED"
    if not snapshot.gateway:
        return "Act A -> Step 2c (before Gateway creation)"
    if not gateway_valid or not target_valid:
        return "Step 2c (create/repair Gateway and target)"
    if not snapshot.runtime:
        return "Step 3 -> Step 4 (before Runtime creation)"
    if not runtime_valid:
        return "Step 4 (Runtime provisioning)"
    return "Go-live -> Act D"


def _summary(report: Report) -> str:
    return " | ".join(
        f"{name} {report.states.get(name, '—')}"
        for name in ("stacks", "memory", "gateway", "target", "runtime", "worker")
    )


def render(stage: str, report: Report) -> None:
    print(f"MAM336  {REGION}  account {report.states.get('account', 'unknown')}")
    print("steps   Prep -> A -> B -> 1 -> 2a -> 2b -> 2c -> 3 -> config -> 4 -> live -> C -> D")
    print(f"now     {stage}")
    print(f"state   {_summary(report)}")
    for item in report.fixes:
        print(f"FIX     {item}")
    for item in report.waits:
        print(f"WAIT    {item}")
    grouped_errors: dict[str, list[str]] = {}
    for item in report.inspection_errors:
        component, detail = item.split(": ", 1)
        detail = "ExpiredToken" if detail.startswith("ExpiredToken") else detail
        grouped_errors.setdefault(detail, []).append(component)
    for detail, components in grouped_errors.items():
        print(
            f"CHECK   AWS: {detail} ({len(components)} read(s))"
            " -> refresh credentials/permissions, then rerun"
        )
    for item in report.notes:
        print(f"NOTE    {item}")


def main() -> int:
    report = Report()
    if APP_NAME != "orderdesk":
        report.fix(
            "app name",
            f"ORDERDESK_APP_NAME={APP_NAME}",
            "the live session scripts support only orderdesk; unset it",
        )
    try:
        snapshot = collect(report)
    except Exception as exc:  # noqa: BLE001 - clean failure for missing/expired credentials
        report.inspect_error("AWS", exc)
        render("inspection unavailable", report)
        return 2

    stacks_ready = validate_stacks(snapshot, report)
    validate_values(snapshot, report, stacks_ready)
    memory_valid = validate_memory(snapshot, report)
    gateway_valid = validate_gateway(snapshot, report)
    target_valid = validate_target(snapshot, report, gateway_valid)
    runtime_valid = validate_runtime(snapshot, report, gateway_valid, target_valid)
    validate_worker(snapshot, report)
    stage = (
        "inspection unavailable"
        if report.inspection_errors
        else _stage(
            snapshot,
            stacks_ready,
            memory_valid,
            gateway_valid,
            target_valid,
            runtime_valid,
            report,
        )
    )
    render(stage, report)
    if report.inspection_errors:
        return 2
    return 1 if report.fixes else 0


if __name__ == "__main__":
    sys.exit(main())
