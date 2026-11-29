# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Agrega zona horaria de usuario y compañía para fechas predeterminadas.

La fecha contable propuesta se calcula en la zona del usuario, luego en la de
la compañía y, por último, en la del sistema (#1514). Las filas existentes
quedan en ``NULL`` y conservan el comportamiento local previo.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision = "20261128_0004"
down_revision: str | None = "20261128_0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _missing_column(inspector: sa.Inspector, table: str, column: str) -> bool:
    """Indica si la tabla existe y aún no tiene la columna."""
    if not inspector.has_table(table):
        return False
    return column not in {item["name"] for item in inspector.get_columns(table)}


def upgrade() -> None:
    """Agrega ``user.timezone`` y ``entity.timezone`` de forma idempotente."""
    inspector = sa.inspect(op.get_bind())
    if _missing_column(inspector, "user", "timezone"):
        op.add_column("user", sa.Column("timezone", sa.String(length=64), nullable=True))
    if _missing_column(inspector, "entity", "timezone"):
        op.add_column("entity", sa.Column("timezone", sa.String(length=64), nullable=True))


def downgrade() -> None:
    """Retira las columnas de zona horaria si existen."""
    inspector = sa.inspect(op.get_bind())
    if inspector.has_table("user") and not _missing_column(inspector, "user", "timezone"):
        op.drop_column("user", "timezone")
    if inspector.has_table("entity") and not _missing_column(inspector, "entity", "timezone"):
        op.drop_column("entity", "timezone")
