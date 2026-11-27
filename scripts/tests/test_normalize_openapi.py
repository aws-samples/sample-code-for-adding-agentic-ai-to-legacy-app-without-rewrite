# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Unit tests for the OpenAPI normalizer (scripts/steps/normalize_openapi.py + openapi_support.py).

Stdlib only: no AWS, no network (the spec fetch is monkeypatched).

    .venv-infra/bin/python -m pytest scripts/tests -q
"""

import normalize_openapi as normalizer
import openapi_support

# --- spec normalization ----------------------------------------------------------------


def test_collapse_decimal_union_to_number_preserving_constraints():
    schema = {
        "amount": {
            "anyOf": [{"type": "number", "exclusiveMinimum": 0.0}, {"type": "string"}],
            "title": "Amount",
        }
    }
    normalizer._collapse_scalar_unions(schema)
    amt = schema["amount"]
    assert amt["type"] == "number"
    assert amt["exclusiveMinimum"] == 0.0
    assert amt["title"] == "Amount"
    assert "anyOf" not in amt


def test_collapse_optional_scalar_drops_null():
    schema = {"when": {"anyOf": [{"type": "string", "format": "date-time"}, {"type": "null"}]}}
    normalizer._collapse_scalar_unions(schema)
    assert schema["when"]["type"] == "string"
    assert schema["when"].get("format") == "date-time"
    assert "anyOf" not in schema["when"]


def test_mixed_union_with_object_branch_is_left_untouched():
    node = {"field": {"anyOf": [{"$ref": "#/components/schemas/Thing"}, {"type": "string"}]}}
    normalizer._collapse_scalar_unions(node)
    # Must not silently drop the object/$ref alternative.
    assert "anyOf" in node["field"]


def test_prefers_number_over_string_and_recurses_into_properties():
    spec = {
        "components": {
            "schemas": {
                "R": {
                    "type": "object",
                    "properties": {
                        "amount": {"anyOf": [{"type": "string"}, {"type": "number"}]},
                    },
                }
            }
        }
    }
    normalizer._collapse_scalar_unions(spec)
    assert spec["components"]["schemas"]["R"]["properties"]["amount"]["type"] == "number"


def test_shorten_operation_ids_produces_short_unique_slugs():
    spec = {
        "paths": {
            "/orders/{order_id}": {"get": {"operationId": "get_order_orders__order_id__get"}},
            "/orders/{order_id}/shipment": {"get": {"operationId": "x"}},
            "/orders/{order_id}/refunds": {
                "post": {"operationId": "create_refund_orders__order_id__refunds_post"}
            },
            "/tickets": {"get": {"operationId": "list_tickets_tickets_get"}},
            "/healthz": {"get": {"operationId": "healthz_healthz_get"}},
        }
    }
    normalizer._shorten_operation_ids(spec)
    ids = {m["operationId"] for ops in spec["paths"].values() for m in ops.values()}
    assert ids == {
        "get_orders",
        "get_orders_shipment",
        "post_orders_refunds",
        "get_tickets",
        "get_healthz",
    }
    # Every resulting tool name "<target>___<opId>" must fit Bedrock's 64-char limit.
    for opid in ids:
        assert len(f"orderdesk-api-target___{opid}") <= 64


def test_shorten_operation_ids_truncates_deep_paths_within_limit():
    deep = "/" + "/".join(f"segment{i}" for i in range(20))  # very deep path
    spec = {"paths": {deep: {"get": {"operationId": "x"}}}}
    normalizer._shorten_operation_ids(spec)
    opid = spec["paths"][deep]["get"]["operationId"]
    assert len(f"{openapi_support.TARGET_NAME}___{opid}") <= openapi_support.TOOL_NAME_LIMIT


def test_shorten_operation_ids_dedupes_collisions():
    spec = {
        "paths": {
            "/a/{x}": {"get": {"operationId": "one"}},
            "/a/{y}": {"get": {"operationId": "two"}},  # same slug base get_a -> must dedupe
        }
    }
    normalizer._shorten_operation_ids(spec)
    ids = [m["operationId"] for ops in spec["paths"].values() for m in ops.values()]
    assert sorted(ids) == ["get_a", "get_a_2"]


def test_fetch_openapi_patches_servers_and_normalizes(monkeypatch):
    import json as _json

    raw = {
        "servers": [{"url": "http://internal"}],
        "components": {
            "schemas": {
                "RefundCreate": {
                    "properties": {
                        "amount": {
                            "anyOf": [
                                {"type": "number", "exclusiveMinimum": 0.0},
                                {"type": "string"},
                            ]
                        },
                    }
                }
            }
        },
    }

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return _json.dumps(raw).encode()

    monkeypatch.setattr(normalizer.urllib.request, "urlopen", lambda *a, **k: _Resp())
    out = _json.loads(normalizer.fetch_openapi("http://spec", "https://legacy-app.example"))
    assert out["servers"] == [{"url": "https://legacy-app.example"}]
    assert out["components"]["schemas"]["RefundCreate"]["properties"]["amount"]["type"] == "number"
    assert "anyOf" not in _json.dumps(out)


def _legacy_app_like_spec():
    """The legacy application's operation set, including the over-broad legacy PATCH."""
    return {
        "paths": {
            "/orders/{order_id}": {"get": {"operationId": "x"}, "patch": {"operationId": "y"}},
            "/orders/{order_id}/shipment": {"get": {"operationId": "x"}},
            "/orders/{order_id}/refunds": {"post": {"operationId": "x"}},
            "/tickets": {"get": {"operationId": "x"}},
            "/healthz": {"get": {"operationId": "x"}},
        }
    }


def _slugs(spec):
    return {m["operationId"] for ops in spec["paths"].values() for m in ops.values()}


def test_prune_operations_keeps_only_the_allowlist():
    spec = _legacy_app_like_spec()
    allowed = {"get_orders", "get_orders_shipment", "get_tickets", "post_orders_refunds"}
    dropped = openapi_support.prune_operations(spec, allowed)
    normalizer._shorten_operation_ids(spec)
    assert _slugs(spec) == allowed
    assert sorted(dropped) == ["get_healthz", "patch_orders"]


def test_prune_operations_removes_the_over_broad_patch_but_keeps_the_get_on_the_same_path():
    """The hazard is one method on a shared path — pruning must be per-operation, not per-path."""
    spec = _legacy_app_like_spec()
    openapi_support.prune_operations(spec, {"get_orders"})
    assert set(spec["paths"]["/orders/{order_id}"]) == {"get"}


def test_prune_operations_drops_paths_left_with_no_operations():
    spec = _legacy_app_like_spec()
    openapi_support.prune_operations(spec, {"get_orders"})
    assert "/healthz" not in spec["paths"]
    assert "/orders/{order_id}/refunds" not in spec["paths"]


def test_prune_operations_matches_base_slugs_so_collisions_stand_or_fall_together():
    """Documents the deliberate limit: the allowlist cannot split a base-slug collision.

    `/a/{x}` and `/a/{y}` both derive `get_a`, and the dedupe suffix that separates them is assigned
    later and depends on iteration order — so it is not something an allowlist could target stably.
    Both survive one entry, and both are dropped by its absence.
    """

    def colliding():
        return {
            "paths": {
                "/a/{x}": {"get": {"operationId": "one"}},
                "/a/{y}": {"get": {"operationId": "two"}},
                "/b": {"get": {"operationId": "three"}},
            }
        }

    # Stand together: one `get_a` entry keeps both.
    kept = colliding()
    assert openapi_support.prune_operations(kept, {"get_a", "get_b"}) == []
    normalizer._shorten_operation_ids(kept)
    assert _slugs(kept) == {"get_a", "get_a_2", "get_b"}

    # Fall together: without that entry both go, and only they do.
    dropped = colliding()
    assert openapi_support.prune_operations(dropped, {"get_b"}) == ["get_a", "get_a"]
    assert set(dropped["paths"]) == {"/b"}


def test_prune_operations_matches_the_name_before_dedupe_not_after():
    """The reason pruning runs before shortening: `_2` suffixes must not affect allowlist matching.

    Here the allowlist names only the base slug. If matching happened after `_shorten_operation_ids`,
    the second operation would already be `get_a_2` and would miss the entry — making the allowlist's
    behaviour depend on unrelated endpoints elsewhere in the spec.
    """
    spec = {
        "paths": {
            "/a/{x}": {"get": {"operationId": "one"}},
            "/a/{y}": {"get": {"operationId": "two"}},
            "/b": {"get": {"operationId": "three"}},
        }
    }
    openapi_support.prune_operations(spec, {"get_a"})
    assert "/b" not in spec["paths"]
    normalizer._shorten_operation_ids(spec)
    assert _slugs(spec) == {"get_a", "get_a_2"}


def test_fetch_openapi_without_an_allowlist_ingests_everything(monkeypatch):
    """The permissive default is the point: a Gateway pointed at a legacy spec takes all of it."""
    import json as _json

    spec = _legacy_app_like_spec()

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return _json.dumps(spec).encode()

    monkeypatch.setattr(normalizer.urllib.request, "urlopen", lambda *a, **k: _Resp())
    out = _json.loads(normalizer.fetch_openapi("http://spec", "https://legacy-app.example"))
    # Every operation in the legacy spec becomes a tool: all six, the over-broad PATCH included.
    assert _slugs(out) == {
        "get_orders",
        "patch_orders",
        "get_orders_shipment",
        "post_orders_refunds",
        "get_tickets",
        "get_healthz",
    }

    # The shipped allowlist: four tools, the over-broad PATCH and the liveness probe left out.
    curated = _json.loads(
        normalizer.fetch_openapi(
            "http://spec",
            "https://legacy-app.example",
            openapi_support.TARGET_NAME,
            normalizer.ALLOW,
        )
    )
    assert _slugs(curated) == set(normalizer.ALLOW)
    assert set(normalizer.ALLOW) == {
        "get_orders",
        "get_orders_shipment",
        "get_tickets",
        "post_orders_refunds",
    }


def test_an_empty_allowlist_ingests_nothing(monkeypatch):
    """An allowlist is closed by default: an empty one grants no tools, it does not mean "all"."""
    import json as _json

    spec = _legacy_app_like_spec()

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return _json.dumps(spec).encode()

    monkeypatch.setattr(normalizer.urllib.request, "urlopen", lambda *a, **k: _Resp())
    out = _json.loads(
        normalizer.fetch_openapi(
            "http://spec", "https://legacy-app.example", openapi_support.TARGET_NAME, []
        )
    )
    assert _slugs(out) == set()


# --- the operationId budget tracks the target name ----------------------------------------------


def test_operation_id_budget_shrinks_with_a_longer_target_name():
    default_name = "orderdesk-api-target"  # 20 characters
    longer_name = "orderdesk-api-target-v2-canary"  # 30 characters
    assert len(longer_name) > len(default_name)
    default_budget = openapi_support.operation_id_budget(default_name)
    longer_budget = openapi_support.operation_id_budget(longer_name)
    assert default_budget == 41  # 64 - 20 - len("___")
    assert longer_budget == 31  # ten characters longer, ten fewer for the operationId
    assert longer_budget < default_budget


def test_shortened_operation_ids_respect_the_passed_target_name():
    """A long target name must shrink the operationIds, or the resulting tool names exceed 64 chars
    and fail at model call time rather than at deploy."""
    long_name = "a-very-long-gateway-target-name-indeed"
    spec = {
        "paths": {
            "/shipments/{tracking_number}/service-credit-claims/history": {
                "get": {"operationId": "some_verbose_generated_operation_id"}
            }
        }
    }
    normalizer._shorten_operation_ids(spec, long_name)
    slug = spec["paths"]["/shipments/{tracking_number}/service-credit-claims/history"]["get"][
        "operationId"
    ]
    assert len(slug) <= openapi_support.operation_id_budget(long_name)
    assert len(f"{long_name}___{slug}") <= 64
