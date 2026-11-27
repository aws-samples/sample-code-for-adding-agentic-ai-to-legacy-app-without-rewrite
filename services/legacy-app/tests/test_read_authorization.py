# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Reads require configured support-group access, not authentication alone.

Both demo reps have it (Mary through `refund`, John through `standard`) because this support desk
uses group-level access rather than record ownership; a valid token in neither group is refused.
"""

import pytest

from tests.conftest import TEST_CUSTOMER_ID, TEST_ORDER_ID

READS = [
    f"/orders/{TEST_ORDER_ID}",
    f"/orders/{TEST_ORDER_ID}/shipment",
    f"/tickets?customerId={TEST_CUSTOMER_ID}",
]


@pytest.mark.parametrize("path", READS)
def test_a_standard_rep_can_read(client, as_john, path):
    assert client.get(path).status_code == 200


@pytest.mark.parametrize("path", READS)
def test_a_refund_rep_can_read(client, as_mary, path):
    assert client.get(path).status_code == 200


@pytest.mark.parametrize("path", READS)
def test_a_valid_token_without_a_support_role_is_refused(client, as_nobody, path):
    resp = client.get(path)
    assert resp.status_code == 403
    assert resp.json()["error"] == {"code": "forbidden", "message": "Requires support rep role"}


def test_the_refund_still_needs_the_refund_role(client, as_john):
    resp = client.post(
        f"/orders/{TEST_ORDER_ID}/refunds",
        headers={"Idempotency-Key": "read-authz-test"},
        json={"amount": 1, "currency": "USD", "reason": "test"},
    )
    assert resp.status_code == 403
    assert resp.json()["error"]["message"] == "Requires refund capability"
