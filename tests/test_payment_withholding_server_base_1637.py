# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1637: la base de retención del pago se calcula en el servidor.

El snapshot fiscal del pago se persistía sin `server_subtotal`, por lo que la
base de una regla de retención provenía del payload y podía inflar el margen de
asignación. Además, una línea manual no finita convertía el límite en infinito.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from cacao_accounting.bancos.services import _finalize_and_commit_payment, _payment_withholding_total
from cacao_accounting.database import (
    Accounts,
    Party,
    PaymentEntry,
    PurchaseInvoice,
    TaxRule,
    User,
    database,
)
from cacao_accounting.fiscal_persistence_service import load_document_fiscal_lines

FECHA = date(2026, 5, 20)


def _factura_pendiente(app, monto: str = "200") -> tuple[str, str, str]:
    """Crea factura aprobada y devuelve (invoice_id, supplier_id, rule_id)."""
    with app.app_context():
        sufijo = uuid4().hex[:6].upper()
        proveedor = database.session.execute(database.select(Party).filter_by(code="PRV001")).scalar_one()
        cuenta = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="5201")).scalar_one()
        factura = PurchaseInvoice(
            company="cacao",
            posting_date=FECHA,
            docstatus=1,
            document_no=f"PI-1637-{sufijo}",
            document_type="purchase_invoice",
            supplier_id=proveedor.id,
            supplier_name=proveedor.name,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            total=Decimal(monto),
            grand_total=Decimal(monto),
            base_grand_total=Decimal(monto),
            outstanding_amount=Decimal(monto),
        )
        database.session.add(factura)
        database.session.flush()
        regla = TaxRule(
            company="cacao",
            name=f"Retención pago {sufijo}",
            concept="withholding",
            applies_to="purchase",
            tax_type="withholding",
            recognition_event="payment_confirmed",
            rate=Decimal("10"),
            account_id=str(cuenta.id),
            is_active=True,
        )
        database.session.add(regla)
        database.session.commit()
        return factura.id, str(proveedor.id), regla.id


def _pago(
    app,
    supplier_id: str,
    *,
    currency: str = "NIO",
    amount: str = "100",
    exchange_rate: str = "1",
) -> tuple[str, str]:
    """Crea el pago y devuelve (payment_id, admin_id)."""
    with app.app_context():
        admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        pago = PaymentEntry(
            company="cacao",
            payment_type="pay",
            party_type="supplier",
            party_id=supplier_id,
            posting_date=FECHA,
            paid_amount=Decimal(amount),
            currency=currency,
            transaction_currency=currency,
            base_currency="NIO",
            exchange_rate=Decimal(exchange_rate),
        )
        database.session.add(pago)
        database.session.flush()
        database.session.commit()
        return pago.id, str(admin.id)


def _payload(
    factura_id: str, regla_id: str, *, base: str, importe: str, manual: bool = False, discount: str | None = None
) -> dict:
    """Payload de pago con una línea de retención."""
    linea = {
        "source_rule_id": None if manual else regla_id,
        "manual": manual,
        "concept": "withholding",
        "type": "withholding",
        "calculation_method": "manual" if manual else "percentage",
        "base_amount": base,
        "rate": "10",
        "amount": importe,
        "accounting_treatment": "separate_tax_account",
        "affects_document_total": False,
    }
    reference = {"reference_type": "purchase_invoice", "reference_id": factura_id, "allocated_amount": "200"}
    if discount is not None:
        reference["discount_amount"] = discount
    return {
        "lines": [reference],
        "tax_lines": [linea],
    }


def test_el_payload_no_puede_inflar_la_base_de_retencion(app, entorno_contable):
    """Con base 1000 en el payload la retención real es 20 y el pago no pasa."""
    del entorno_contable
    factura_id, supplier_id, regla_id = _factura_pendiente(app)
    payment_id, _admin = _pago(app, supplier_id)

    with app.app_context(), app.test_request_context("/cash_management/payment/new", method="POST"):
        pago = database.session.get(PaymentEntry, payment_id)
        with pytest.raises(ValueError, match="no puede ser mayor"):
            _finalize_and_commit_payment(
                pago,
                _payload(factura_id, regla_id, base="1000", importe="100"),
                Decimal("100"),
            )
        database.session.rollback()


def test_pago_multimoneda_usa_la_base_de_pago_no_la_documental(app, entorno_contable):
    """La retención usa el importe en moneda del pago, no el asignado en el documento."""
    del entorno_contable
    factura_id, supplier_id, regla_id = _factura_pendiente(app, monto="200")
    payment_id, _admin = _pago(app, supplier_id, currency="USD", amount="1", exchange_rate="36.5")

    with app.app_context(), app.test_request_context("/cash_management/payment/new", method="POST"):
        pago = database.session.get(PaymentEntry, payment_id)
        with pytest.raises(ValueError, match="no puede ser mayor"):
            _finalize_and_commit_payment(
                pago,
                _payload(factura_id, regla_id, base="1000", importe="100"),
                Decimal("1"),
            )
        database.session.rollback()


def test_descuento_reduce_la_base_de_retencion_del_pago(app, entorno_contable):
    """Con descuento, la base es el efectivo del pago, no el monto asignado bruto."""
    del entorno_contable
    factura_id, supplier_id, regla_id = _factura_pendiente(app, monto="200")
    payment_id, _admin = _pago(app, supplier_id, amount="150")

    with app.app_context(), app.test_request_context("/cash_management/payment/new", method="POST"):
        pago = database.session.get(PaymentEntry, payment_id)
        _finalize_and_commit_payment(
            pago,
            _payload(factura_id, regla_id, base="1000", importe="100", discount="50"),
            Decimal("150"),
        )

    with app.app_context():
        lineas = load_document_fiscal_lines("payment_entry", payment_id)
        retencion = [linea for linea in lineas if linea.tax_type == "withholding"]
        assert retencion and Decimal(str(retencion[0].base_amount)) == Decimal("150")
        assert _payment_withholding_total(payment_id) == Decimal("15")


def test_la_retencion_calculada_en_servidor_permite_el_pago_correcto(app, entorno_contable):
    """Con efectivo suficiente la retención persistida usa la base asignada."""
    del entorno_contable
    factura_id, supplier_id, regla_id = _factura_pendiente(app)
    payment_id, _admin = _pago(app, supplier_id)

    with app.app_context(), app.test_request_context("/cash_management/payment/new", method="POST"):
        pago = database.session.get(PaymentEntry, payment_id)
        pago.paid_amount = Decimal("200")
        _finalize_and_commit_payment(
            pago,
            _payload(factura_id, regla_id, base="1000", importe="100"),
            Decimal("200"),
        )

    with app.app_context():
        lineas = load_document_fiscal_lines("payment_entry", payment_id)
        retencion = [linea for linea in lineas if linea.tax_type == "withholding"]
        assert retencion and Decimal(str(retencion[0].base_amount)) == Decimal("200")
        assert _payment_withholding_total(payment_id) == Decimal("20")


def test_una_linea_manual_no_finita_se_rechaza(app, entorno_contable):
    """Infinity en la retención manual no puede ampliar el límite del pago."""
    del entorno_contable
    factura_id, supplier_id, regla_id = _factura_pendiente(app)
    payment_id, _admin = _pago(app, supplier_id)

    with app.app_context(), app.test_request_context("/cash_management/payment/new", method="POST"):
        pago = database.session.get(PaymentEntry, payment_id)
        with pytest.raises(ValueError, match="deben ser finitos"):
            _finalize_and_commit_payment(
                pago,
                _payload(factura_id, regla_id, base="1000", importe="Infinity", manual=True),
                Decimal("100"),
            )
        database.session.rollback()
