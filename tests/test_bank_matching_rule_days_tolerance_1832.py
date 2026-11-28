# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1832: la tolerancia de días de la regla no se infla a 7.

``_resolve_rule_tolerances()`` inicializaba la ventana en 7 y solo la ampliaba,
de modo que una regla con ``days_tolerance`` menor a 7 era ignorada en las
sugerencias manuales de conciliación. El 7 debe ser solo el fallback sin reglas.
"""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

from cacao_accounting.bancos.reconciliation_service import _resolve_rule_tolerances
from cacao_accounting.database import BankMatchingRule, Entity, database


def _empresa(entorno) -> str:
    """Código de la compañía aislada del escenario."""
    with entorno.app.app_context():
        return database.session.merge(entorno.company).code


def _regla(company: str, *, days: int, amount: str = "0", active: bool = True, account: str | None = None) -> None:
    """Registra una regla de matching de la compañía."""
    database.session.add(
        BankMatchingRule(
            company=company,
            bank_account_id=account,
            name=f"Regla {days} días",
            days_tolerance=days,
            amount_tolerance=Decimal(amount),
            is_active=active,
        )
    )


def _transaccion(account: str = "BANCO-1832") -> SimpleNamespace:
    return SimpleNamespace(bank_account_id=account)


def test_la_regla_de_un_dia_goberna_la_ventana(entorno_contable_aislado):
    """Una regla de 1 día debe devolver 1, no el fallback de 7."""
    app = entorno_contable_aislado.app
    empresa = _empresa(entorno_contable_aislado)
    with app.app_context():
        _regla(empresa, days=1, amount="5")
        database.session.commit()

        assert _resolve_rule_tolerances(_transaccion(), empresa) == (1, Decimal("5"))


def test_sin_reglas_se_conserva_el_fallback_de_siete_dias(entorno_contable_aislado):
    """Sin reglas aplicables se mantienen los valores históricos."""
    app = entorno_contable_aislado.app
    empresa = _empresa(entorno_contable_aislado)
    with app.app_context():
        assert _resolve_rule_tolerances(_transaccion(), empresa) == (7, Decimal("0"))


def test_varias_reglas_toman_la_ventana_mayor_entre_ellas(entorno_contable_aislado):
    """Con dos reglas aplicables se usa la mayor ventana configurada."""
    app = entorno_contable_aislado.app
    empresa = _empresa(entorno_contable_aislado)
    with app.app_context():
        _regla(empresa, days=1, amount="2")
        _regla(empresa, days=3, amount="4")
        database.session.commit()

        assert _resolve_rule_tolerances(_transaccion(), empresa) == (3, Decimal("4"))


def test_las_reglas_inactivas_o_de_otra_cuenta_no_aplican(entorno_contable_aislado):
    """Solo las reglas activas de la compañía afectan la ventana."""
    app = entorno_contable_aislado.app
    empresa = _empresa(entorno_contable_aislado)
    with app.app_context():
        otra = f"otra-{uuid4().hex[:6]}"
        database.session.add(Entity(code=otra, name="Otra", company_name="Otra SA", tax_id="X", currency="NIO"))
        database.session.flush()
        _regla(empresa, days=1, active=False)
        _regla(otra, days=2)
        database.session.commit()

        assert _resolve_rule_tolerances(_transaccion(), empresa) == (7, Decimal("0"))
