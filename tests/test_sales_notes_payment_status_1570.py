# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#1570: las notas de venta reflejan su saldo pendiente en el estado.

`_payment_status` calculaba estados por saldo solo para `sales_invoice`. La
nota de débito, la nota de crédito y la devolución de venta tienen saldo AR
propio y `compute_outstanding_amount` resuelve su subtipo, pero el estado
visible quedaba como "Abierto" sin comunicar el cobro/reembolso pendiente.
"""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

import pytest

from cacao_accounting.document_flow import status as status_module
from cacao_accounting.document_flow.status import _payment_status


@pytest.mark.parametrize(
    "doctype",
    ["sales_invoice", "sales_debit_note", "sales_credit_note", "sales_return"],
)
def test_nota_de_venta_con_saldo_refleja_pendiente_cobrar(doctype, monkeypatch):
    """Un subtipo de venta con saldo positivo informa el cobro pendiente (#1570)."""
    documento = SimpleNamespace(grand_total=Decimal("10"))
    monkeypatch.setattr(status_module, "compute_outstanding_amount", lambda _doc: Decimal("10"))

    estado = _payment_status(doctype, documento)

    assert estado is not None
    assert estado.code == "pending_collection"


@pytest.mark.parametrize(
    "doctype",
    ["sales_invoice", "sales_debit_note", "sales_credit_note", "sales_return"],
)
def test_nota_de_venta_saldada_se_reporta_pagada(doctype, monkeypatch):
    """Sin saldo pendiente el subtipo de venta queda cobrado."""
    documento = SimpleNamespace(grand_total=Decimal("10"))
    monkeypatch.setattr(status_module, "compute_outstanding_amount", lambda _doc: Decimal("0"))

    estado = _payment_status(doctype, documento)

    assert estado is not None
    assert estado.code == "paid"


@pytest.mark.parametrize("doctype", ["sales_debit_note", "sales_credit_note", "sales_return"])
def test_subtipo_de_venta_con_pago_parcial(doctype, monkeypatch):
    """Un saldo parcial informa pago parcial, igual que la factura."""
    documento = SimpleNamespace(grand_total=Decimal("10"))
    monkeypatch.setattr(status_module, "compute_outstanding_amount", lambda _doc: Decimal("4"))

    estado = _payment_status(doctype, documento)

    assert estado is not None
    assert estado.code == "partially_paid"


def test_tipo_sin_saldo_no_calcula_estado():
    """Un tipo fuera del contrato de saldos sigue devolviendo None."""
    documento = SimpleNamespace(grand_total=Decimal("10"))
    assert _payment_status("sales_order", documento) is None
