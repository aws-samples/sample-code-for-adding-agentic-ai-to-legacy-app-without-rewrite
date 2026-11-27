# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Write the legacy application's OpenAPI document, made Gateway-ready, to a file.

The AgentCore Gateway ingests an OpenAPI document and turns every operation in it into a tool. The
legacy application's own document trips its validator in two places, so this fixes the *description*
of the app, never the app: it collapses a two-typed amount into one type, and shortens the generated
operation ids so every tool name fits the model's 64-character limit. It also points ``servers`` at
the app, and keeps only the operations in ``ALLOW``, which is how the tool surface is decided.
``scripts/steps/add_openapi_target.sh`` calls it; in the session, you paste the file it writes into
the console.

    env -u AWS_PROFILE -u AWS_DEFAULT_PROFILE -u AWS_DEFAULT_REGION AWS_REGION=us-west-2 \
        services/agent/.venv/bin/python scripts/steps/normalize_openapi.py [output_path]

The app's URLs come from the ``<app>-legacy-app`` stack outputs (see ``_demo_env.py``). The helpers
this file calls but the session does not walk through are in ``openapi_support.py``.
"""

import argparse
import json
import pathlib
import sys
import urllib.request
from collections.abc import Iterable

from openapi_support import (
    TARGET_NAME,
    iter_operations,
    operation_id_budget,
    operation_slug,
    prune_operations,
)

# A fixed, predictable path on your own machine, deliberately not tempfile.gettempdir(): in the
# session you copy exactly `/tmp/orderdesk-openapi.json` into the AgentCore console (Step 2b), so it
# has to be short, readable and stable. gettempdir() would yield
# `/var/folders/<random>/T/...` on macOS and make that step unreadable.
_DEFAULT_OUT = "/tmp/orderdesk-openapi.json"  # nosec B108 — see above; dev-only helper script
_SCALAR_PREFERENCE = ("number", "integer", "string", "boolean")
_SCALAR_RANK = {t: i for i, t in enumerate(_SCALAR_PREFERENCE)}


def _collapse_scalar_unions(node) -> None:
    """Collapse ``anyOf``/``oneOf`` all-scalar unions into a single scalar schema, in place.

    The Gateway's request validator does not handle union schemas: given
    ``amount: anyOf[{number},{string}]`` (how Pydantic renders a ``Decimal``), it rejects every value
    with "object expected", so the tool is uncallable. The app still applies its own validation on
    every request. Only all-scalar unions are collapsed (preferring number > integer > string >
    boolean, dropping a ``null`` branch); a union with an object or ``$ref`` branch is left alone.
    """
    if isinstance(node, dict):
        for key in ("anyOf", "oneOf"):
            branches = node.get(key)
            if isinstance(branches, list) and branches:
                non_null = [
                    b for b in branches if not (isinstance(b, dict) and b.get("type") == "null")
                ]
                scalars = [
                    b
                    for b in non_null
                    if isinstance(b, dict) and b.get("type") in _SCALAR_PREFERENCE
                ]
                if scalars and len(scalars) == len(non_null):
                    chosen = min(scalars, key=lambda b: _SCALAR_RANK.get(b.get("type"), 99))
                    node.pop(key, None)
                    for k, v in chosen.items():
                        node.setdefault(k, v)
        for value in list(node.values()):
            _collapse_scalar_unions(value)
    elif isinstance(node, list):
        for item in node:
            _collapse_scalar_unions(item)


def _shorten_operation_ids(spec: dict, target_name: str = TARGET_NAME) -> None:
    """Rewrite each operation's ``operationId`` to ``<method>_<path segments without params>``.

    The Gateway names each tool ``<targetName>___<operationId>``. FastAPI generates verbose ids (e.g.
    ``create_refund_orders__order_id__refunds_post``) that push a tool name past Bedrock Converse's
    64-character limit, and one over-long name fails every model call, not just that tool's. The new
    id (``post_orders_refunds``) is short, unique and readable in the tool trace.
    """
    budget = operation_id_budget(target_name)
    seen: set[str] = set()
    for path, _ops, method, op in iter_operations(spec):
        base = operation_slug(method, path, budget)
        slug = base
        i = 2
        while slug in seen:
            suffix = f"_{i}"
            slug = base[: budget - len(suffix)] + suffix
            i += 1
        seen.add(slug)
        op["operationId"] = slug


# The tool surface: the operations the agent may call, by their shortened names. Every other operation
# in the app's spec never becomes a tool. Left out: the liveness probe, and the legacy PATCH, which
# writes any field of an order on nothing but a valid token.
ALLOW = ("get_orders", "get_orders_shipment", "get_tickets", "post_orders_refunds")


def fetch_openapi(
    openapi_url: str,
    base_url: str,
    target_name: str = TARGET_NAME,
    allowed_operations: Iterable[str] | None = None,
) -> str:
    """Fetch the app's OpenAPI and return the Gateway-ready spec as a JSON string.

    ``allowed_operations`` is the tool allowlist: operations not in it never become tools. ``None``
    ingests everything, as a gateway pointed at a legacy spec does; an empty allowlist, nothing.
    """
    # `openapi_url` is infrastructure-supplied (the app's CloudFront HTTPS endpoint), not user input, so the
    # file:// concern the scanners flag for urlopen is not reachable here.
    # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected
    with urllib.request.urlopen(openapi_url, timeout=25) as resp:  # noqa: S310  # nosec B310
        spec = json.loads(resp.read().decode())
    # The Gateway calls the service at the OpenAPI `servers` URL; use its CloudFront HTTPS endpoint.
    spec["servers"] = [{"url": base_url}]
    # Restrict the agent's surface to the operations it needs, BEFORE anything renames them.
    if allowed_operations is not None:
        prune_operations(spec, set(allowed_operations), target_name)
    _collapse_scalar_unions(spec)
    _shorten_operation_ids(spec, target_name)
    return json.dumps(spec)


def main(out_path: str = _DEFAULT_OUT) -> None:
    # The stack outputs, read by the shared helper beside the verify scripts. Imported here, not at the
    # top, so the functions above need no AWS (and scripts/tests can import this file).
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "verify"))
    import _demo_env as env

    urls = (
        env.legacy_application_openapi_url(),
        env.legacy_application_url(),
        TARGET_NAME,
    )
    spec_json = fetch_openapi(*urls, ALLOW)
    out = pathlib.Path(out_path)
    out.write_text(spec_json, encoding="utf-8")
    # Print what was decided: every operation in the app's spec, its writes marked.
    every = sorted(
        op["operationId"] for *_, op in iter_operations(json.loads(fetch_openapi(*urls)))
    )
    for name in every:
        write = "WRITE" if name.startswith(("post_", "patch_", "put_", "delete_")) else ""
        print(f"  {write:5}  {name:22}{'' if name in ALLOW else 'left out'}".rstrip())
    print(f"wrote {out}: {len(ALLOW)} of the app's {len(every)} operations become tools")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("out_path", nargs="?", default=_DEFAULT_OUT)
    main(parser.parse_args().out_path)
    sys.exit(0)
