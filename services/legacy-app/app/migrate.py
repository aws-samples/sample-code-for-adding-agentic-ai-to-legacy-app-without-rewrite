# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Automatic schema migration for the OrderDesk legacy application.

The ORM models in ``app.models`` are the single source of truth for the schema. This runs
``create_all`` against the configured database, which is idempotent (it only creates missing
tables), so every deploy migrates the schema automatically, without a separate
migration framework. Run at container start by ``app.bootstrap``, or via ``python -m app.migrate``.
"""

import logging

from sqlalchemy import inspect
from sqlalchemy.engine import Engine
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.schema import CreateColumn, DDLElement

from . import models  # noqa: F401 -- registers Base.metadata  # pylint: disable=unused-import
from .db import Base, get_engine

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO)


class _AddColumn(DDLElement):
    """Compile an ADD COLUMN statement with dialect-aware identifier quoting."""

    inherit_cache = False

    def __init__(self, table, column):
        self.table = table
        self.column = column


@compiles(_AddColumn)
def _compile_add_column(element, compiler, **kwargs):
    table = compiler.preparer.format_table(element.table)
    column = compiler.process(CreateColumn(element.column), **kwargs)
    return f"ALTER TABLE {table} ADD COLUMN {column}"


def _add_missing_columns(engine: Engine) -> int:
    """Add columns that the current models require and a live table does not contain.

    ``create_all`` creates missing tables but never alters an existing table. This step ensures
    every modeled column exists before request handling begins, without introducing a full migration
    framework.

    Deliberately additive only: it adds columns (nullable, or with a server default) and never
    drops, renames, retypes or backfills anything; beyond that, use a migration tool. ``ADD COLUMN``
    with this spelling is supported by both dialects this app targets (PostgreSQL and SQLite).
    """
    inspector = inspect(engine)
    added = 0
    for table in Base.metadata.sorted_tables:
        if not inspector.has_table(table.name):
            continue  # create_all just made it, or will — either way it is already current
        existing = {c["name"] for c in inspector.get_columns(table.name)}
        for column in table.columns:
            if column.name in existing:
                continue
            if not column.nullable and column.server_default is None:
                # Existing rows would have no value to put here. Refuse rather than guess.
                logger.warning(
                    "skipping non-nullable column %s.%s — needs a real migration",
                    table.name,
                    column.name,
                )
                continue
            with engine.begin() as conn:
                conn.execute(_AddColumn(table, column))
            logger.info("added column %s.%s", table.name, column.name)
            added += 1
    return added


def run_migrations() -> None:
    engine = get_engine()
    Base.metadata.create_all(engine)
    added = _add_missing_columns(engine)
    logger.info(
        "Schema migration complete (%d tables ensured, %d columns added)",
        len(Base.metadata.tables),
        added,
    )


if __name__ == "__main__":
    run_migrations()
