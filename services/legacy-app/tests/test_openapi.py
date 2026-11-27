# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
def test_openapi_document_is_valid_v3(client):
    resp = client.get("/openapi.json")
    assert resp.status_code == 200
    doc = resp.json()
    # Runtime OpenAPI 3 document.
    assert doc["openapi"].startswith("3.")
    assert doc["info"]["title"] == "OrderDesk API"
    assert "/healthz" in doc["paths"]


def test_every_response_has_browser_and_cache_security_headers(client):
    resp = client.get("/healthz")
    assert resp.status_code == 200
    assert resp.headers["cache-control"] == "no-store"
    assert resp.headers["strict-transport-security"] == "max-age=31536000"
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["x-frame-options"] == "DENY"
    assert resp.headers["referrer-policy"] == "no-referrer"
    assert "frame-ancestors 'none'" in resp.headers["content-security-policy"]
