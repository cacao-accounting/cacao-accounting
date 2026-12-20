# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Add an auditable final-billing document for import charges.

Revision ID: 20261218_0003
Revises: 20261218_0002
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

from cacao_accounting.database.decimal import ExactNumeric
from cacao_accounting.database.utc import UTCDateTime

revision: str = "20261218_0003"
down_revision: str | None = "20261218_0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create a closure document without changing existing accounting evidence."""
    op.create_table(
        "import_landed_cost_charge_closure",
        sa.Column("id", sa.String(26), primary_key=True, nullable=False),
        sa.Column(
            "charge_id",
            sa.String(26),
            sa.ForeignKey("import_landed_cost_charge.id", ondelete="RESTRICT", onupdate="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "previous_closure_id",
            sa.String(26),
            sa.ForeignKey("import_landed_cost_charge_closure.id", ondelete="RESTRICT", onupdate="CASCADE"),
            nullable=True,
        ),
        sa.Column("invoice_lines_snapshot", sa.Text(), nullable=False),
        sa.Column("recognized_base_amount", ExactNumeric(24, 8), nullable=False),
        sa.Column("invoiced_base_amount", ExactNumeric(24, 8), nullable=False),
        sa.Column("adjustment_base_amount", ExactNumeric(24, 8), nullable=False),
        sa.Column("docstatus", sa.Integer(), nullable=False),
        sa.Column("posting_date", sa.Date(), nullable=True),
        sa.Column("document_date", sa.Date(), nullable=True),
        sa.Column(
            "company", sa.String(10), sa.ForeignKey("entity.code", ondelete="RESTRICT", onupdate="CASCADE"), nullable=True
        ),
        sa.Column("document_no", sa.String(100), nullable=True),
        sa.Column(
            "naming_series_id",
            sa.String(26),
            sa.ForeignKey("naming_series.id", ondelete="SET NULL", onupdate="CASCADE"),
            nullable=True,
        ),
        sa.Column(
            "external_counter_id",
            sa.String(26),
            sa.ForeignKey("external_counter.id", ondelete="SET NULL", onupdate="CASCADE"),
            nullable=True,
        ),
        sa.Column("external_number", sa.String(100), nullable=True),
        sa.Column(
            "transaction_currency",
            sa.String(10),
            sa.ForeignKey("currency.code", ondelete="RESTRICT", onupdate="CASCADE"),
            nullable=True,
        ),
        sa.Column(
            "base_currency",
            sa.String(10),
            sa.ForeignKey("currency.code", ondelete="RESTRICT", onupdate="CASCADE"),
            nullable=True,
        ),
        sa.Column("exchange_rate", ExactNumeric(20, 9), nullable=True),
        sa.Column("is_reversal", sa.Boolean(), nullable=False),
        sa.Column("reversal_of", sa.String(26), nullable=True),
        sa.Column("voucher_type", sa.String(50), nullable=True),
        sa.Column("voucher_id", sa.String(26), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("cancelled_at", UTCDateTime(), nullable=True),
        sa.Column("cancelled_by", sa.String(26), nullable=True),
        sa.Column("cancel_reason", sa.Text(), nullable=True),
        sa.Column("status", sa.String(50), nullable=True),
        sa.Column("created", UTCDateTime(), nullable=False),
        sa.Column("created_by", sa.String(26), nullable=True),
        sa.Column("modified", UTCDateTime(), nullable=True),
        sa.Column("modified_by", sa.String(26), nullable=True),
        sa.CheckConstraint("docstatus IN (0, 1, 2)", name="ck_import_landed_cost_charge_closure_docstatus_vocab"),
    )
    for column in (
        "charge_id",
        "previous_closure_id",
        "docstatus",
        "posting_date",
        "company",
        "document_no",
        "external_counter_id",
        "external_number",
        "voucher_type",
        "voucher_id",
    ):
        op.create_index(f"ix_import_landed_cost_charge_closure_{column}", "import_landed_cost_charge_closure", [column])


def downgrade() -> None:
    """Refuse to remove a closure document that contains accounting evidence."""
    closure = sa.table("import_landed_cost_charge_closure", sa.column("id"))
    if op.get_bind().execute(sa.select(sa.literal(1)).select_from(closure).limit(1)).first():
        raise RuntimeError("Cannot downgrade landed-cost closure migration while closure documents exist.")
    op.drop_table("import_landed_cost_charge_closure")
