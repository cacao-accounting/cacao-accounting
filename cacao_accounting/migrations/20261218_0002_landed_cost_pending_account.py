# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Add the company default account for unbilled import costs.

Revision ID: 20261218_0002
Revises: 20260809_0001
Create Date: 2026-12-18
"""

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op

revision: str = "20261218_0002"
down_revision: str | None = "20260809_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add landed-cost clearing, order, receipt and supplier-invoice links."""
    with op.batch_alter_table("company_default_account") as batch_op:
        batch_op.add_column(sa.Column("landed_cost_pending_account_id", sa.String(length=26), nullable=True))
        batch_op.create_foreign_key(
            "fk_company_default_account_landed_cost_pending_account",
            "accounts",
            ["landed_cost_pending_account_id"],
            ["id"],
            ondelete="RESTRICT",
            onupdate="CASCADE",
        )

    with op.batch_alter_table("import_landed_cost") as batch_op:
        batch_op.alter_column(
            "purchase_invoice_id",
            existing_type=sa.String(length=26),
            nullable=True,
        )
        batch_op.add_column(sa.Column("purchase_order_id", sa.String(length=26), nullable=True))
        batch_op.create_foreign_key(
            "fk_import_landed_cost_purchase_order",
            "purchase_order",
            ["purchase_order_id"],
            ["id"],
            ondelete="RESTRICT",
            onupdate="CASCADE",
        )
        batch_op.create_index("ix_import_landed_cost_purchase_order_id", ["purchase_order_id"], unique=False)

    with op.batch_alter_table("purchase_receipt") as batch_op:
        batch_op.add_column(sa.Column("import_landed_cost_id", sa.String(length=26), nullable=True))
        batch_op.create_foreign_key(
            "fk_purchase_receipt_import_landed_cost",
            "import_landed_cost",
            ["import_landed_cost_id"],
            ["id"],
            ondelete="RESTRICT",
            onupdate="CASCADE",
        )
        batch_op.create_index("ix_purchase_receipt_import_landed_cost_id", ["import_landed_cost_id"], unique=False)

    with op.batch_alter_table("import_landed_cost_charge") as batch_op:
        batch_op.add_column(sa.Column("supplier_id", sa.String(length=26), nullable=True))
        batch_op.add_column(sa.Column("support_reference", sa.Text(), nullable=True))
        batch_op.create_foreign_key(
            "fk_import_landed_cost_charge_supplier",
            "party",
            ["supplier_id"],
            ["id"],
            ondelete="RESTRICT",
            onupdate="CASCADE",
        )
        batch_op.create_index("ix_import_landed_cost_charge_supplier_id", ["supplier_id"], unique=False)

    with op.batch_alter_table("purchase_invoice_item") as batch_op:
        batch_op.add_column(sa.Column("import_landed_cost_charge_id", sa.String(length=26), nullable=True))
        batch_op.create_foreign_key(
            "fk_purchase_invoice_item_landed_cost_charge",
            "import_landed_cost_charge",
            ["import_landed_cost_charge_id"],
            ["id"],
            ondelete="RESTRICT",
            onupdate="CASCADE",
        )
        batch_op.create_index(
            "ix_purchase_invoice_item_import_landed_cost_charge_id", ["import_landed_cost_charge_id"], unique=False
        )

    with op.batch_alter_table("purchase_invoice") as batch_op:
        batch_op.add_column(sa.Column("import_landed_cost_id", sa.String(length=26), nullable=True))
        batch_op.create_foreign_key(
            "fk_purchase_invoice_import_landed_cost",
            "import_landed_cost",
            ["import_landed_cost_id"],
            ["id"],
            ondelete="RESTRICT",
            onupdate="CASCADE",
        )
        batch_op.create_index("ix_purchase_invoice_import_landed_cost_id", ["import_landed_cost_id"], unique=False)


def downgrade() -> None:
    """Remove the landed-cost links and account setting."""
    connection = op.get_bind()
    new_data_columns = (
        ("company_default_account", "landed_cost_pending_account_id"),
        ("import_landed_cost", "purchase_order_id"),
        ("purchase_receipt", "import_landed_cost_id"),
        ("import_landed_cost_charge", "supplier_id"),
        ("import_landed_cost_charge", "support_reference"),
        ("purchase_invoice_item", "import_landed_cost_charge_id"),
        ("purchase_invoice", "import_landed_cost_id"),
    )
    for table_name, column_name in new_data_columns:
        data_column: Any = sa.column(column_name)
        data_table = sa.table(table_name, data_column)
        has_new_data = connection.execute(
            sa.select(sa.literal(1)).select_from(data_table).where(data_column.is_not(None)).limit(1)
        ).first()
        if has_new_data:
            raise RuntimeError(f"Cannot downgrade landed-cost migration while {table_name}.{column_name} contains data.")

    landed_cost = sa.table("import_landed_cost", sa.column("purchase_invoice_id"))
    missing_source = connection.execute(
        sa.select(sa.literal(1)).select_from(landed_cost).where(landed_cost.c.purchase_invoice_id.is_(None)).limit(1)
    ).first()
    if missing_source:
        raise RuntimeError("Cannot downgrade landed-cost migration while an import shipment has no source invoice.")

    with op.batch_alter_table("purchase_invoice") as batch_op:
        batch_op.drop_index("ix_purchase_invoice_import_landed_cost_id")
        batch_op.drop_column("import_landed_cost_id")

    with op.batch_alter_table("purchase_invoice_item") as batch_op:
        batch_op.drop_index("ix_purchase_invoice_item_import_landed_cost_charge_id")
        batch_op.drop_column("import_landed_cost_charge_id")

    with op.batch_alter_table("import_landed_cost_charge") as batch_op:
        batch_op.drop_index("ix_import_landed_cost_charge_supplier_id")
        batch_op.drop_column("support_reference")
        batch_op.drop_column("supplier_id")

    with op.batch_alter_table("purchase_receipt") as batch_op:
        batch_op.drop_index("ix_purchase_receipt_import_landed_cost_id")
        batch_op.drop_column("import_landed_cost_id")

    with op.batch_alter_table("import_landed_cost") as batch_op:
        batch_op.drop_index("ix_import_landed_cost_purchase_order_id")
        batch_op.drop_column("purchase_order_id")
        batch_op.alter_column(
            "purchase_invoice_id",
            existing_type=sa.String(length=26),
            nullable=False,
        )

    with op.batch_alter_table("company_default_account") as batch_op:
        batch_op.drop_column("landed_cost_pending_account_id")
