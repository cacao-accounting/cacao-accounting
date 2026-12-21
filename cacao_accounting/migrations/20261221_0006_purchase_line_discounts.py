# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Propagate commercial line discounts through purchase documents.

Revision ID: 20261221_0006
Revises: 20261221_0005
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "20261221_0006"
down_revision: str | None = "20261221_0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLES = ("purchase_receipt_item", "purchase_invoice_item")


def upgrade() -> None:
    """Add percentage and amount discounts to receipt and invoice lines."""
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())
    for table in _TABLES:
        if table not in tables:
            continue
        existing = {column["name"] for column in inspector.get_columns(table)}
        with op.batch_alter_table(table) as batch_op:
            if "discount_percentage" not in existing:
                batch_op.add_column(sa.Column("discount_percentage", sa.Numeric(20, 9), nullable=True))
            if "discount_amount" not in existing:
                batch_op.add_column(sa.Column("discount_amount", sa.Numeric(24, 8), nullable=True))


def downgrade() -> None:
    """Keep the discount columns as historical pricing evidence."""
    return
