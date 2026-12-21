# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Persist withholding evidence on petty cash expenses.

Revision ID: 20261221_0002
Revises: 20261221_0001
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "20261221_0002"
down_revision: str | None = "20261221_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_COLUMNS = (
    sa.Column("taxable_base", sa.Numeric(24, 8), nullable=True),
    sa.Column("withholding_amount", sa.Numeric(24, 8), nullable=True),
    sa.Column("net_cash_amount", sa.Numeric(24, 8), nullable=True),
    sa.Column("withholding_account_id", sa.String(26), nullable=True),
    sa.Column("withholding_tax_rule_id", sa.String(26), nullable=True),
)


def upgrade() -> None:
    """Add the withholding columns without rewriting existing expenses."""
    inspector = sa.inspect(op.get_bind())
    if "petty_cash_expense" not in inspector.get_table_names():
        return
    existing = {column["name"] for column in inspector.get_columns("petty_cash_expense")}
    missing = [column for column in _COLUMNS if column.name not in existing]
    if not missing:
        return
    with op.batch_alter_table("petty_cash_expense") as batch_op:
        for column in missing:
            batch_op.add_column(column)


def downgrade() -> None:
    """Keep the columns: they are the audit evidence of posted withholdings."""
    return
