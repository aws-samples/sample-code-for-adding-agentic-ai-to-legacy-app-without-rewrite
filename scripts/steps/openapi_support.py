# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Supporting code for the spec normalizer: tool-name arithmetic and the operation allowlist.

What ``normalize_openapi.py`` calls but the session does not walk through.
"""

import re

HTTP_METHODS = {"get", "post", "put", "patch", "delete", "head", "options"}

# Default Gateway target name; tool names are "<targetName>___<operationId>". The target name is a
# *parameter* everywhere (not a constant read at point of use), because the operationId budget is
# derived from it: a longer target name silently shrinks the budget, and if the name used at creation
# ever diverged from the name used for shortening, the resulting over-long tool names would fail at
# model call time rather than at deploy.
TARGET_NAME = "orderdesk-api-target"
TOOL_NAME_LIMIT = 64  # Bedrock Converse toolSpec.name max length


def operation_id_budget(target_name: str = TARGET_NAME) -> int:
    """Max operationId length such that ``<target_name>___<operationId>`` fits the tool-name limit."""
    return TOOL_NAME_LIMIT - len(target_name) - len("___")


def operation_slug(method: str, path: str, budget: int) -> str:
    """The base operationId slug for one operation: ``<method>_<non-param path segments>``.

    Shared by ``_shorten_operation_ids`` and ``prune_operations`` so the name an allowlist is matched
    against and the name the tool ends up with are the same string by construction.
    """
    segments = [
        s for s in path.strip("/").split("/") if s and not (s.startswith("{") and s.endswith("}"))
    ]
    base = "_".join([method.lower(), *segments]) or method.lower()
    return re.sub(r"[^a-zA-Z0-9_]", "_", base)[:budget]


def iter_operations(spec: dict):
    """Yield ``(path, ops_dict, method, op)`` for every HTTP operation in the spec."""
    for path, ops in (spec.get("paths") or {}).items():
        if not isinstance(ops, dict):
            continue
        for method, op in list(ops.items()):
            if method.lower() not in HTTP_METHODS or not isinstance(op, dict):
                continue
            yield path, ops, method, op


def prune_operations(spec: dict, allowed: set[str], target_name: str = TARGET_NAME) -> list[str]:
    """Drop every operation whose slug is not in ``allowed``, in place. Returns the dropped slugs.

    **This is the control that decides an agent's write surface.** A Gateway OpenAPI target ingests
    every operation in the spec it is given and turns each one into a tool the model may call, so the
    spec *is* the permission grant. A legacy API's spec was not written to be one (in this app,
    ``patch_orders`` — see ``services/legacy-app/app/routes/order_admin.py``). Prompting the model not
    to call a tool is not a substitute: the tool is either absent or reachable.

    Runs BEFORE ``_shorten_operation_ids``, so the allowlist is matched against the **base** slug — the
    only name that is stable, because the final operationId can pick up a ``_2`` suffix depending on
    what *other* operations are in the spec. The cost: two operations colliding on one base slug stand
    or fall together, which is acceptable because their tool names could not tell them apart either.
    """
    budget = operation_id_budget(target_name)
    dropped: list[str] = []
    for path, ops, method, _op in iter_operations(spec):
        slug = operation_slug(method, path, budget)
        if slug not in allowed:
            del ops[method]
            dropped.append(slug)
    # A path whose every operation was pruned would otherwise remain as an empty object.
    spec["paths"] = {
        path: ops
        for path, ops in (spec.get("paths") or {}).items()
        if not isinstance(ops, dict) or any(m.lower() in HTTP_METHODS for m in ops)
    }
    return dropped
