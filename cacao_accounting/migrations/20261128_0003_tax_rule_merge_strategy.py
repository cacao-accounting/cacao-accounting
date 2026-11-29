# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Agrega ``tax_rule.merge_strategy`` para resolver precedencia fiscal.

El motor sumaba todas las reglas del mismo concepto aunque una regla de
compañía debía sustituir a la global. La estrategia se persiste por regla con
valores ``override``, ``append``, ``exclude`` y ``replace_group``; las filas
existentes conservan ``override`` como predeterminado (#1634).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision = "20261128_0003"
down_revision: str | None = "20261128_0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _missing_merge_strategy(inspector: sa.Inspector) -> bool:
    """Indica si la tabla existe y aún no tiene la columna."""
    if not inspector.has_table("tax_rule"):
        return False
    return "merge_strategy" not in {column["name"] for column in inspector.get_columns("tax_rule")}


def upgrade() -> None:
    """Agrega ``tax_rule.merge_strategy`` de forma idempotente."""
    if _missing_merge_strategy(sa.inspect(op.get_bind())):
        op.add_column(
            "tax_rule",
            sa.Column("merge_strategy", sa.String(length=20), nullable=False, server_default="override"),
        )


def downgrade() -> None:
    """Retira el índice y ``tax_rule.merge_strategy`` si existen."""
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("tax_rule") or _missing_merge_strategy(inspector):
        return
    index_names = {index["name"] for index in inspector.get_indexes("tax_rule")}
    if "ix_tax_rule_merge_strategy" in index_names:
        op.drop_index("ix_tax_rule_merge_strategy", table_name="tax_rule")
    op.drop_column("tax_rule", "merge_strategy")
