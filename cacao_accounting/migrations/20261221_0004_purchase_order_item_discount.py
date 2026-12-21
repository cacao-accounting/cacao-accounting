# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Store line discounts on purchase orders.

Revision ID: 20261221_0004
Revises: 20261221_0003
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "20261221_0004"
down_revision: str | None = "20261221_0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add percentage and amount discounts without rewriting ordered lines."""
    inspector = sa.inspect(op.get_bind())
    if "purchase_order_item" not in inspector.get_table_names():
        return
    existing = {column["name"] for column in inspector.get_columns("purchase_order_item")}
    with op.batch_alter_table("purchase_order_item") as batch_op:
        if "discount_percentage" not in existing:
            batch_op.add_column(sa.Column("discount_percentage", sa.Numeric(20, 9), nullable=True))
        if "discount_amount" not in existing:
            batch_op.add_column(sa.Column("discount_amount", sa.Numeric(24, 8), nullable=True))


def downgrade() -> None:
    """Keep the discount columns as historical pricing evidence."""
    return
