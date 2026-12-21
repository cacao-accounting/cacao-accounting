# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Persist the denomination breakdown of a petty cash count.

Revision ID: 20261221_0003
Revises: 20261221_0002
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

from cacao_accounting.database.utc import UTCDateTime

revision: str = "20261221_0003"
down_revision: str | None = "20261221_0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create the optional denomination table."""
    inspector = sa.inspect(op.get_bind())
    if "petty_cash_reconciliation_denomination" in inspector.get_table_names():
        return
    if "petty_cash_reconciliation" not in inspector.get_table_names():
        return
    op.create_table(
        "petty_cash_reconciliation_denomination",
        sa.Column("id", sa.String(26), primary_key=True, nullable=False),
        sa.Column(
            "reconciliation_id",
            sa.String(26),
            sa.ForeignKey("petty_cash_reconciliation.id", ondelete="CASCADE", onupdate="CASCADE"),
            nullable=False,
        ),
        sa.Column("denomination", sa.Numeric(20, 8), nullable=True),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("amount", sa.Numeric(24, 8), nullable=True),
        sa.Column("status", sa.String(50), nullable=True),
        sa.Column("created", UTCDateTime(), nullable=False),
        sa.Column("created_by", sa.String(26), nullable=True),
        sa.Column("modified", UTCDateTime(), nullable=True),
        sa.Column("modified_by", sa.String(26), nullable=True),
        sa.UniqueConstraint("reconciliation_id", "denomination", name="uq_petty_cash_reconciliation_denomination"),
    )
    op.create_index(
        "ix_petty_cash_reconciliation_denomination_reconciliation_id",
        "petty_cash_reconciliation_denomination",
        ["reconciliation_id"],
    )


def downgrade() -> None:
    """Keep the count detail as audit evidence."""
    return
