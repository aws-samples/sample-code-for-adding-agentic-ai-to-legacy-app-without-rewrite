# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
from sqlalchemy import inspect

from app.db import get_engine


def test_migrations_create_expected_tables():
    inspector = inspect(get_engine())
    tables = set(inspector.get_table_names())
    assert {"customers", "orders", "order_items", "shipments", "tickets", "refunds"} <= tables


def test_refunds_have_idempotency_unique_constraint():
    inspector = inspect(get_engine())
    uniques = inspector.get_unique_constraints("refunds")
    cols = {tuple(u["column_names"]) for u in uniques}
    assert ("order_id", "idempotency_key") in cols


def test_customers_carry_contact_columns():
    """The contact columns must survive migration — the response redaction (Step 2c) needs them."""
    inspector = inspect(get_engine())
    cols = {c["name"] for c in inspector.get_columns("customers")}
    assert {"phone", "street_address"} <= cols


def test_add_missing_columns_completes_a_partial_table(tmp_path):
    """A table missing current model columns is completed before request handling."""
    from sqlalchemy import create_engine, text

    from app.migrate import _add_missing_columns

    engine = create_engine(f"sqlite+pysqlite:///{tmp_path / 'legacy.db'}")
    # A minimal customers table without the current phone and street-address columns.
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE customers (id CHAR(32) NOT NULL PRIMARY KEY, name VARCHAR(200), "
                "email VARCHAR(320), created_at DATETIME)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO customers VALUES ('1111', 'Martha Rivera', "
                "'martha_rivera@example.com', '2026-01-01 00:00:00')"
            )
        )

    added = _add_missing_columns(engine)

    cols = {c["name"] for c in inspect(engine).get_columns("customers")}
    assert {"phone", "street_address"} <= cols
    assert added >= 2
    with engine.connect() as conn:
        # Additive only: the existing row is still there, with NULL for the new columns.
        assert conn.execute(text("SELECT name, phone FROM customers")).fetchall() == [
            ("Martha Rivera", None)
        ]
    # Idempotent: a second pass finds nothing left to add.
    assert _add_missing_columns(engine) == 0


def test_add_column_quotes_identifiers():
    """Generated migration DDL quotes table and column names through the active dialect."""
    from sqlalchemy import Column, Integer, MetaData, String, Table, create_engine

    from app.migrate import _AddColumn

    engine = create_engine("sqlite+pysqlite:///:memory:")
    metadata = MetaData()
    table = Table("select", metadata, Column("id", Integer, primary_key=True))
    metadata.create_all(engine)
    column = Column("from", String(20))
    table.append_column(column)

    with engine.begin() as conn:
        conn.execute(_AddColumn(table, column))

    assert {c["name"] for c in inspect(engine).get_columns("select")} == {"id", "from"}
