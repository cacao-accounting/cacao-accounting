# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Persist fiscal lines of petty cash expenses.

Revision ID: 20261221_0005
Revises: 20261221_0004
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

from cacao_accounting.database.utc import UTCDateTime

revision: str = "20261221_0005"
down_revision: str | None = "20261221_0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create the fiscal line table for petty cash expenses."""
    inspector = sa.inspect(op.get_bind())
    if "petty_cash_expense" not in inspector.get_table_names():
        return
    if "petty_cash_expense_tax_line" in inspector.get_table_names():
        return
    op.create_table(
        "petty_cash_expense_tax_line",
        sa.Column("id", sa.String(26), primary_key=True, nullable=False),
        sa.Column(
            "expense_id",
            sa.String(26),
            sa.ForeignKey("petty_cash_expense.id", ondelete="CASCADE", onupdate="CASCADE"),
            nullable=False,
        ),
        sa.Column("tax_rule_id", sa.String(26), nullable=True),
        sa.Column("concept", sa.String(100), nullable=False),
        sa.Column("base_amount", sa.Numeric(24, 8), nullable=True),
        sa.Column("rate", sa.Numeric(20, 9), nullable=True),
        sa.Column("amount", sa.Numeric(24, 8), nullable=True),
        sa.Column("account_id", sa.String(26), nullable=True),
        sa.Column("is_included", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("is_exempt", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("status", sa.String(50), nullable=True),
        sa.Column("created", UTCDateTime(), nullable=False),
        sa.Column("created_by", sa.String(26), nullable=True),
        sa.Column("modified", UTCDateTime(), nullable=True),
        sa.Column("modified_by", sa.String(26), nullable=True),
    )
    op.create_index(
        "ix_petty_cash_expense_tax_line_expense_id",
        "petty_cash_expense_tax_line",
        ["expense_id"],
    )


def downgrade() -> None:
    """Keep the fiscal lines as audit evidence."""
    return
