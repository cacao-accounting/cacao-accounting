# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1538: la importación bancaria rechaza cuentas inactivas."""

from __future__ import annotations

from datetime import date
from uuid import uuid4

import pytest

from cacao_accounting.database import Bank, BankAccount, BankTransaction, database
from cacao_accounting.imports.adapters.bank_statement import BankStatementAdapter

FECHA = date(2026, 5, 15)


@pytest.fixture
def cuenta_inactiva(entorno_contable_aislado):
    """Crea una cuenta bancaria inactiva de la compañía."""
    with entorno_contable_aislado.app.app_context():
        sufijo = uuid4().hex[:6].upper()
        banco = Bank(name=f"Banco {sufijo}")
        database.session.add(banco)
        database.session.flush()
        cuenta = BankAccount(
            company="cacao",
            bank_id=banco.id,
            account_name=f"Cuenta {sufijo}",
            account_no=f"INA-{sufijo}",
            currency="NIO",
            is_active=False,
        )
        database.session.add(cuenta)
        database.session.commit()
        return entorno_contable_aislado, cuenta.id


def _fila(cuenta_id: str) -> dict:
    return {
        "bank_account_id": cuenta_id,
        "posting_date": FECHA.isoformat(),
        "reference_number": f"REF-{uuid4().hex[:8]}",
        "description": "Movimiento",
        "deposit": "10",
        "withdrawal": None,
    }


def test_validacion_rechaza_cuenta_inactiva(cuenta_inactiva):
    """validate_document reporta la cuenta inactiva antes de persistir."""
    entorno, cuenta_id = cuenta_inactiva
    with entorno.app.app_context():
        errores = BankStatementAdapter().validate_document([_fila(cuenta_id)], {"company_id": "cacao"})

        assert any("inactiva" in error.lower() for error in errores)


def test_persistencia_rechaza_cuenta_inactiva(cuenta_inactiva):
    """persist_document revalida el estado de la cuenta bajo el lock."""
    entorno, cuenta_id = cuenta_inactiva
    with entorno.app.app_context():
        adapter = BankStatementAdapter()
        documento = adapter.build_document([_fila(cuenta_id)], {"company_id": "cacao"})

        with pytest.raises(ValueError, match="inactiva"):
            adapter.persist_document(documento)

        transactions = (
            database.session.execute(database.select(BankTransaction).where(BankTransaction.bank_account_id == cuenta_id))
            .scalars()
            .all()
        )
        assert transactions == []
