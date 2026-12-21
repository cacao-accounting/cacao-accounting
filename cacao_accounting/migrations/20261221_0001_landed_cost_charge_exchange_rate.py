# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Store the exchange rate used by each import landed-cost charge.

Revision ID: 20261221_0001
Revises: 20261218_0004
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "20261221_0001"
down_revision: str | None = "20261218_0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the optional per-charge rate without rewriting existing amounts."""
    inspector = sa.inspect(op.get_bind())
    columns = {column["name"] for column in inspector.get_columns("import_landed_cost_charge")}
    if "exchange_rate" not in columns:
        with op.batch_alter_table("import_landed_cost_charge") as batch_op:
            batch_op.add_column(sa.Column("exchange_rate", sa.Numeric(20, 9), nullable=True))


def downgrade() -> None:
    """Keep the optional rate: it is historical evidence of the charge value.

    La columna es nullable y el esquema anterior sigue funcionando con ella;
    reconstruir la tabla para eliminarla arriesga perder la trazabilidad del
    importe base ya registrado.
    """
    return
