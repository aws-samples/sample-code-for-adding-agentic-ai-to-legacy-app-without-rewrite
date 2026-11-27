# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
from tests.conftest import TEST_CUSTOMER_ID


def test_list_tickets_for_customer(client, as_mary):
    resp = client.get(f"/tickets?customerId={TEST_CUSTOMER_ID}")
    assert resp.status_code == 200
    tickets = resp.json()
    assert len(tickets) >= 2
    assert all(t["customer_id"] == str(TEST_CUSTOMER_ID) for t in tickets)


def test_missing_customer_id_is_validation_error(client, as_mary):
    resp = client.get("/tickets")
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "unprocessable_entity"


def test_tickets_require_auth(client):
    resp = client.get(f"/tickets?customerId={TEST_CUSTOMER_ID}")
    assert resp.status_code == 401
