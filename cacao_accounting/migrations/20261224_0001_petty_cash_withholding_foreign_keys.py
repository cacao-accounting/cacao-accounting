# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Restore the model foreign keys of petty-cash withholding evidence.

Revision ID: 20261224_0001
Revises: 20261221_0006

Las revisiones 20261221_0002 y 20261221_0005 agregaron las columnas de
retención y de líneas fiscales sin las claves foráneas que los modelos
declaran (``PettyCashExpense.withholding_account_id`` /
``withholding_tax_rule_id`` y ``PettyCashExpenseTaxLine.account_id`` /
``tax_rule_id``). El contrato estructural (#1898) compara esas firmas, así
que una base migrada a ``head`` quedaba clasificada como ``partial`` y el
servidor se negaba a arrancar. Esta revisión completa el contrato sin
reescribir evidencia existente.
"""

from collections.abc import Sequence
from typing import Any

from alembic import op
import sqlalchemy as sa

revision: str = "20261224_0001"
down_revision: str | None = "20261221_0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TARGETS = (
    (
        "petty_cash_expense",
        "fk_petty_cash_expense_withholding_account",
        "withholding_account_id",
        "accounts",
        "RESTRICT",
        "CASCADE",
    ),
    (
        "petty_cash_expense",
        "fk_petty_cash_expense_withholding_tax_rule",
        "withholding_tax_rule_id",
        "tax_rule",
        "SET NULL",
        "CASCADE",
    ),
    (
        "petty_cash_expense_tax_line",
        "fk_petty_cash_expense_tax_line_account",
        "account_id",
        "accounts",
        "RESTRICT",
        "CASCADE",
    ),
    (
        "petty_cash_expense_tax_line",
        "fk_petty_cash_expense_tax_line_tax_rule",
        "tax_rule_id",
        "tax_rule",
        "SET NULL",
        "CASCADE",
    ),
)


def _firmas_existentes(inspector: Any, tabla: str) -> set[tuple[tuple[str, ...], str, tuple[str, ...]]]:
    """Devuelve las firmas de las claves foráneas reflejadas en la tabla."""
    return {
        (
            tuple(foreign_key.get("constrained_columns") or ()),
            str(foreign_key.get("referred_table") or ""),
            tuple(foreign_key.get("referred_columns") or ()),
        )
        for foreign_key in inspector.get_foreign_keys(tabla)
    }


def _nombres_existentes(inspector: Any, tabla: str) -> set[str]:
    """Devuelve los nombres de restricción reflejados en la tabla."""
    return {str(foreign_key.get("name") or "") for foreign_key in inspector.get_foreign_keys(tabla)}


def upgrade() -> None:
    """Agrega las claves foráneas faltantes sin reescribir datos."""
    inspector = sa.inspect(op.get_bind())
    tablas = set(inspector.get_table_names())
    for tabla, nombre, columna, referencia, ondelete, onupdate in _TARGETS:
        if tabla not in tablas or referencia not in tablas:
            continue
        firma = ((columna,), referencia, ("id",))
        if firma in _firmas_existentes(inspector, tabla):
            continue
        with op.batch_alter_table(tabla) as batch:
            batch.create_foreign_key(nombre, referencia, [columna], ["id"], ondelete=ondelete, onupdate=onupdate)


def downgrade() -> None:
    """Retira solo las restricciones; las columnas quedan como evidencia."""
    inspector = sa.inspect(op.get_bind())
    tablas = set(inspector.get_table_names())
    for tabla, nombre, columna, referencia, ondelete, onupdate in _TARGETS:
        if tabla not in tablas or nombre not in _nombres_existentes(inspector, tabla):
            continue
        with op.batch_alter_table(tabla) as batch:
            batch.drop_constraint(nombre, type_="foreignkey")
