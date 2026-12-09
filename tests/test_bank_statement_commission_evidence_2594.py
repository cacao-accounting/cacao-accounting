# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2594: una comisión bancaria es evidencia pendiente, no una operación.

El retiro importado sin referencia ni documento asociado debe conservarse como
movimiento del extracto pendiente de conciliar, sin generar asientos GL ni
obligaciones AR/AP ficticias.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import select

from cacao_accounting.bancos.reconciliation_service import bank_transaction_pending_amount
from cacao_accounting.database import (
    ARAPLedgerEntry,
    ARAPOpenItem,
    Accounts,
    Bank,
    BankAccount,
    BankTransaction,
    GLEntry,
    database,
)
from cacao_accounting.imports.adapters.bank_statement import BankStatementAdapter

FECHA = date(2026, 5, 15)


def _crear_cuenta_bancaria() -> str:
    """Crea una cuenta bancaria en NIO asociada a la cuenta GL de bancos."""
    sufijo = uuid4().hex[:8]
    banco_gl = database.session.execute(select(Accounts).filter_by(entity="cacao", code="1102")).scalar_one()
    bank = Bank(name=f"Banco comisión {sufijo}", is_active=True)
    database.session.add(bank)
    database.session.flush()
    cuenta = BankAccount(
        bank_id=bank.id,
        company="cacao",
        account_name=f"Cuenta comisión {sufijo}",
        account_no=f"COM-{sufijo}",
        currency="NIO",
        gl_account_id=banco_gl.id,
        is_active=True,
    )
    database.session.add(cuenta)
    database.session.flush()
    return str(cuenta.id)


def _contar_evidencia_contable() -> tuple[int, int, int]:
    """Cuenta asientos GL y registros AR/AP existentes."""
    return (
        len(database.session.execute(select(GLEntry.id)).all()),
        len(database.session.execute(select(ARAPLedgerEntry.id)).all()),
        len(database.session.execute(select(ARAPOpenItem.id)).all()),
    )


def test_comision_importada_queda_pendiente_sin_generar_contabilidad(entorno_contable_aislado):
    """El retiro sin documento se importa como evidencia y no contabiliza."""
    app = entorno_contable_aislado.app
    with app.app_context():
        cuenta_id = _crear_cuenta_bancaria()
        antes = _contar_evidencia_contable()
        documento = BankStatementAdapter().build_document(
            [
                {
                    "bank_account_id": cuenta_id,
                    "posting_date": FECHA,
                    "reference_number": "",
                    "description": "Comisión por mantenimiento",
                    "deposit": None,
                    "withdrawal": Decimal("25"),
                }
            ],
            {"company_id": "cacao", "import_fingerprint": f"comision-{uuid4().hex}"},
        )

        BankStatementAdapter().persist_document(documento)
        database.session.commit()

        movimientos = database.session.execute(select(BankTransaction).filter_by(bank_account_id=cuenta_id)).scalars().all()

        assert len(movimientos) == 1
        movimiento = movimientos[0]
        assert movimiento.withdrawal == Decimal("25.00000000")
        assert not movimiento.reference_number
        assert movimiento.import_reference is not None
        assert movimiento.is_reconciled is False
        assert movimiento.payment_entry_id is None
        assert bank_transaction_pending_amount(movimiento) == Decimal("25")
        assert _contar_evidencia_contable() == antes
