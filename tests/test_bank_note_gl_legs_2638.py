# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2638: las notas bancarias resuelven banco y contrapartida sin FK vacía.

El formulario de notas envía siempre ambas patas GL en el payload. En la nota
de crédito el banco es el destino (depósito) y la contrapartida es el origen,
pero el servicio trataba la nota como una transferencia interna y persistía
``paid_to_account_id=''``, lo que hacía fallar el INSERT por FK.
"""

# pylint: disable=redefined-outer-name  # pytest inyecta fixtures como argumentos.

from __future__ import annotations

import json
from uuid import uuid4

import pytest

from cacao_accounting.database import Accounts, Bank, BankAccount, PaymentEntry, database

RUTAS = {
    "debit_note": "/cash_management/payment/debit-note/new",
    "credit_note": "/cash_management/payment/credit-note/new",
}


@pytest.fixture
def cuentas_nota(app, entorno_contable):
    """Cuenta bancaria de cacao y cuentas de contrapartida para las notas."""
    del entorno_contable
    sufijo = uuid4().hex[:6].upper()
    with app.app_context():
        cuenta_banco = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="1102")).scalar_one()
        cuenta_banco.active = True
        cuenta_banco.enabled = True
        cuenta_banco.group = False
        banco = Bank(name=f"Banco nota {sufijo}")
        database.session.add(banco)
        database.session.flush()
        cuenta_bancaria = BankAccount(
            company="cacao",
            bank_id=banco.id,
            account_name="Cuenta nota",
            account_no=f"NOTA-{sufijo}",
            gl_account_id=cuenta_banco.id,
            currency="NIO",
            is_active=True,
        )
        ingreso = Accounts(
            entity="cacao",
            code=f"ING-{sufijo}",
            name="Ingreso nota",
            classification="revenue",
            account_type="income",
            active=True,
            enabled=True,
            group=False,
        )
        gasto = Accounts(
            entity="cacao",
            code=f"GAS-{sufijo}",
            name="Gasto nota",
            classification="expense",
            account_type="expense",
            active=True,
            enabled=True,
            group=False,
        )
        database.session.add_all([cuenta_bancaria, ingreso, gasto])
        database.session.commit()
        return {
            "bank_account": cuenta_bancaria.id,
            "bank_gl": cuenta_banco.id,
            "income": ingreso.id,
            "expense": gasto.id,
        }


@pytest.mark.parametrize(
    ("payment_type", "offset_field", "offset_key", "bank_field"),
    [
        ("debit_note", "paid_to_account_id", "expense", "paid_from_account_id"),
        ("credit_note", "paid_from_account_id", "income", "paid_to_account_id"),
    ],
)
def test_nota_bancaria_resuelve_banco_y_contrapartida(
    app, cuentas_nota, authenticated_client, payment_type, offset_field, offset_key, bank_field
):
    """El banco ocupa la pata de su dirección y la contrapartida la opuesta."""
    referencia = f"RC-{uuid4().hex[:8]}"
    # El formulario de notas envía siempre ambas patas, dejando vacía la que no aplica.
    payload = {
        "payment_type": payment_type,
        "company": "cacao",
        "bank_account_id": cuentas_nota["bank_account"],
        "posting_date": "2026-05-15",
        "paid_amount": "50",
        "currency": "NIO",
        "reference_no": referencia,
        "paid_from_account_id": "",
        "paid_to_account_id": "",
    }
    payload[offset_field] = cuentas_nota[offset_key]

    response = authenticated_client("admin").post(RUTAS[payment_type], data={"payment_payload": json.dumps(payload)})

    assert response.status_code == 302, response.get_data(as_text=True)
    with app.app_context():
        pago = database.session.execute(database.select(PaymentEntry).filter_by(reference_no=referencia)).scalar_one()
        assert getattr(pago, bank_field) == cuentas_nota["bank_gl"]
        assert getattr(pago, offset_field) == cuentas_nota[offset_key]
