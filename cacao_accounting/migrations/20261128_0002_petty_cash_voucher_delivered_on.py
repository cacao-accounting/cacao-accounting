# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Agrega ``petty_cash_voucher.delivered_on`` para cortes históricos.

La conciliación de caja chica reconstruía el saldo de vales abiertos con el
estado actual, así que un borrador entregado después del corte se contaba
como si hubiera estado abierto antes (#1830). La fecha efectiva de entrega se
registra al transicionar el vale y las filas heredadas quedan en ``NULL`` para
conservar ``posting_date`` como evidencia.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision = "20261128_0002"
down_revision: str | None = "20261128_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _missing_delivered_on(inspector: sa.Inspector) -> bool:
    """Indica si la tabla existe y aún no tiene la columna."""
    if not inspector.has_table("petty_cash_voucher"):
        return False
    return "delivered_on" not in {column["name"] for column in inspector.get_columns("petty_cash_voucher")}


def upgrade() -> None:
    """Agrega ``petty_cash_voucher.delivered_on`` de forma idempotente."""
    if _missing_delivered_on(sa.inspect(op.get_bind())):
        op.add_column("petty_cash_voucher", sa.Column("delivered_on", sa.Date(), nullable=True))


def downgrade() -> None:
    """Retira ``petty_cash_voucher.delivered_on`` si existe."""
    inspector = sa.inspect(op.get_bind())
    if inspector.has_table("petty_cash_voucher") and not _missing_delivered_on(inspector):
        op.drop_column("petty_cash_voucher", "delivered_on")
