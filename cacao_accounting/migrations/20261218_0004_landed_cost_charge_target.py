# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Assign each import charge to one shipment line or the whole shipment.

Revision ID: 20261218_0004
Revises: 20261218_0003
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

from cacao_accounting.database.utc import UTCDateTime

revision: str = "20261218_0004"
down_revision: str | None = "20261218_0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create the optional charge-to-line assignment without altering charges."""
    inspector = sa.inspect(op.get_bind())
    if "import_landed_cost_charge_target" not in inspector.get_table_names():
        _create_target_table()
    indexes = {index["name"] for index in sa.inspect(op.get_bind()).get_indexes("import_landed_cost_charge_target")}
    for name, column in (
        ("ix_import_landed_cost_charge_target_charge_id", "charge_id"),
        ("ix_import_landed_cost_charge_target_import_landed_cost_item_id", "import_landed_cost_item_id"),
    ):
        if name not in indexes:
            op.create_index(name, "import_landed_cost_charge_target", [column])


def _create_target_table() -> None:
    """Create the assignment table with both foreign keys."""
    op.create_table(
        "import_landed_cost_charge_target",
        sa.Column("id", sa.String(26), primary_key=True, nullable=False),
        sa.Column(
            "charge_id",
            sa.String(26),
            sa.ForeignKey("import_landed_cost_charge.id", ondelete="CASCADE", onupdate="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "import_landed_cost_item_id",
            sa.String(26),
            sa.ForeignKey("import_landed_cost_item.id", ondelete="RESTRICT", onupdate="CASCADE"),
            nullable=False,
        ),
        sa.Column("status", sa.String(50), nullable=True),
        sa.Column("created", UTCDateTime(), nullable=False),
        sa.Column("created_by", sa.String(26), nullable=True),
        sa.Column("modified", UTCDateTime(), nullable=True),
        sa.Column("modified_by", sa.String(26), nullable=True),
        sa.UniqueConstraint("charge_id", name="uq_import_landed_cost_charge_target_charge"),
    )


def downgrade() -> None:
    """Refuse to discard explicit charge assignments."""
    target = sa.table("import_landed_cost_charge_target", sa.column("id"))
    if op.get_bind().execute(sa.select(sa.literal(1)).select_from(target).limit(1)).first():
        raise RuntimeError("Cannot downgrade landed-cost target migration while charge assignments exist.")
    op.drop_index(
        "ix_import_landed_cost_charge_target_import_landed_cost_item_id",
        table_name="import_landed_cost_charge_target",
    )
    op.drop_index("ix_import_landed_cost_charge_target_charge_id", table_name="import_landed_cost_charge_target")
    op.drop_table("import_landed_cost_charge_target")
