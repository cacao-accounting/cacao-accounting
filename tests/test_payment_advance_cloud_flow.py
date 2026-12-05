# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#1704: el anticipo creado en banca persiste, recarga y se aplica después."""

from __future__ import annotations

import json
import re
from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from cacao_accounting.approval_engine import approved_execution
from cacao_accounting.contabilidad.posting_service import cancel_document, submit_document
from cacao_accounting.database import (
    ARAPLedgerEntry,
    Accounts,
    Bank,
    BankAccount,
    CompanyDefaultAccount,
    GLEntry,
    Party,
    PaymentEntry,
    PaymentReference,
    PurchaseInvoice,
    User,
    database,
)
from cacao_accounting.document_flow.payment import apply_advance_to_invoice
from cacao_accounting.internal_control_service import audit_actor


def _crear_cuenta_anticipo() -> str:
    """Garantiza una cuenta de anticipo a proveedores para la compañía."""
    cuenta = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="1201")).scalar_one_or_none()
    if cuenta is None:
        cuenta = Accounts(
            entity="cacao",
            code="1201",
            name="Anticipos a proveedores",
            classification="asset",
            account_type="supplier_advance",
            group=False,
            active=True,
            enabled=True,
        )
        database.session.add(cuenta)
        database.session.flush()
    return cuenta.id


def _preparar(app) -> dict[str, str]:
    """Crea banco, cuenta bancaria, orden y factura para el anticipo."""
    with app.app_context():
        supplier = database.session.execute(database.select(Party).filter_by(code="PRV001")).scalar_one()
        banco = Bank(name=f"Banco anticipo {uuid4().hex[:6]}", is_active=True)
        database.session.add(banco)
        database.session.flush()
        banco_gl = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="1102")).scalar_one()
        cuenta_bancaria = BankAccount(
            company="cacao",
            bank_id=banco.id,
            account_name="Cuenta anticipo",
            account_no=f"ANT-{uuid4().hex[:6]}",
            currency="NIO",
            gl_account_id=banco_gl.id,
            is_active=True,
        )
        database.session.add(cuenta_bancaria)
        database.session.flush()
        anticipo_id = _crear_cuenta_anticipo()
        defaults = database.session.execute(database.select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
        previous_advance = defaults.supplier_advance_account_id
        defaults.supplier_advance_account_id = anticipo_id
        factura = PurchaseInvoice(
            company="cacao",
            posting_date=date(2026, 5, 15),
            docstatus=1,
            document_no=f"PI-1704-{uuid4().hex[:6]}",
            document_type="purchase_invoice",
            supplier_id=supplier.id,
            supplier_name=supplier.name,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            grand_total=Decimal("25"),
            outstanding_amount=Decimal("25"),
        )
        database.session.add(factura)
        database.session.commit()
        return {
            "banco": cuenta_bancaria.id,
            "factura": factura.id,
            "proveedor": supplier.id,
            "previous_advance": previous_advance,
        }


def _pagar(client, ids: dict[str, str], *, advance: bool | None, amount: str) -> str:
    """Envía el formulario de pago por la ruta real."""
    payload: dict[str, str | bool | list[dict[str, str]]] = {
        "payment_type": "pay",
        "company": "cacao",
        "bank_account_id": ids["banco"],
        "posting_date": "2026-05-15",
        "paid_amount": amount,
        "party_type": "supplier",
        "party_id": ids["proveedor"],
        "lines": [],
    }
    if advance is not None:
        payload["advance_mode"] = advance
    response = client.post("/cash_management/payment/new", data={"payment_payload": json.dumps(payload)})
    assert response.status_code == 302, response.get_data(as_text=True)
    match = re.search(r"/payment/([^/?#]+)", response.headers["Location"])
    assert match is not None, response.headers["Location"]
    return match.group(1)


def _aprobar(app, payment_id: str) -> None:
    """Aprueba y contabiliza el pago recién creado."""
    with app.test_request_context("/"):
        pago = database.session.get(PaymentEntry, payment_id)
        actor = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        with audit_actor(actor.id, actor.name), approved_execution(pago, actor.id):
            submit_document(pago)
        database.session.commit()


def _cancelar(app, payment_id: str) -> None:
    """Cancela el anticipo contabilizado con la autorización de auditoría."""
    with app.test_request_context("/"):
        pago = database.session.get(PaymentEntry, payment_id)
        actor = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        with audit_actor(actor.id, actor.name), approved_execution(pago, actor.id):
            cancel_document(pago, reason="Prueba de cancelación de anticipo", actor_user_id=actor.id)
        database.session.commit()


@pytest.mark.usefixtures("entorno_contable")
def test_anticipo_creado_en_banca_persiste_recarga_y_se_aplica(app, authenticated_client):
    """El flujo real conserva is_advance y permite la aplicación posterior."""
    ids = _preparar(app)
    client = authenticated_client("admin")
    original_mode = app.config.get("MODO_ESCRITORIO")
    original_controls = app.config.get("INTERNAL_CONTROLS_ENFORCE")
    app.config["MODO_ESCRITORIO"] = False
    app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    try:
        payment_id = _pagar(
            client,
            ids,
            advance=True,
            amount="25",
        )
        with app.app_context():
            database.session.remove()
            recargado = database.session.get(PaymentEntry, payment_id)
            assert recargado is not None
            assert recargado.is_advance is True
            assert recargado.unallocated_amount == Decimal("25")
            assert recargado.docstatus == 0

        _aprobar(app, payment_id)
        with app.app_context():
            database.session.remove()
            aprobado = database.session.get(PaymentEntry, payment_id)
            assert aprobado is not None
            assert aprobado.docstatus == 1
            assert aprobado.is_advance is True

            referencia = apply_advance_to_invoice(
                payment_id,
                ids["factura"],
                Decimal("25"),
                date(2026, 5, 20),
            )
            database.session.commit()
            assert referencia.payment_id == payment_id
            assert referencia.reference_id == ids["factura"]
            assert referencia.allocated_amount == Decimal("25")
            assert referencia.payment_amount == Decimal("25")
            assert referencia.payment_exchange_rate == Decimal("1")
            # Factura de 25 NIO menos aplicación de 25 NIO = saldo cero.
            assert referencia.outstanding_amount == Decimal("25")
            assert referencia.outstanding_amount_after == Decimal("0")
            assert database.session.get(PaymentReference, referencia.id) is not None
            factura = database.session.get(PurchaseInvoice, ids["factura"])
            assert factura is not None
            assert factura.outstanding_amount == Decimal("0")

            original_arap_ids = set(
                database.session.scalars(
                    database.select(ARAPLedgerEntry.id).where(ARAPLedgerEntry.document_id.in_([payment_id, ids["factura"]]))
                ).all()
            )
            original_gl_ids = set(
                database.session.scalars(
                    database.select(GLEntry.id).where(GLEntry.voucher_id.in_([payment_id, ids["factura"]]))
                ).all()
            )
            assert original_arap_ids
            assert original_gl_ids

        _cancelar(app, payment_id)
        with app.app_context():
            database.session.remove()
            pago_cancelado = database.session.get(PaymentEntry, payment_id)
            factura = database.session.get(PurchaseInvoice, ids["factura"])
            assert pago_cancelado is not None and pago_cancelado.docstatus == 2
            assert factura is not None and factura.outstanding_amount == Decimal("25")

            current_arap = database.session.scalars(
                database.select(ARAPLedgerEntry).where(ARAPLedgerEntry.document_id.in_([payment_id, ids["factura"]]))
            ).all()
            current_gl = database.session.scalars(
                database.select(GLEntry).where(GLEntry.voucher_id.in_([payment_id, ids["factura"]]))
            ).all()
            assert original_arap_ids <= {entry.id for entry in current_arap}
            assert original_gl_ids <= {entry.id for entry in current_gl}
            assert len(current_arap) > len(original_arap_ids)
            assert len(current_gl) > len(original_gl_ids)
            assert all(entry.is_reversal or entry.is_cancelled for entry in current_gl if entry.id not in original_gl_ids)
    finally:
        with app.app_context():
            defaults = database.session.execute(database.select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
            defaults.supplier_advance_account_id = ids["previous_advance"]
            database.session.commit()
        app.config["MODO_ESCRITORIO"] = original_mode
        app.config["INTERNAL_CONTROLS_ENFORCE"] = original_controls


@pytest.mark.usefixtures("entorno_contable")
def test_pago_normal_persiste_sin_advance_y_no_se_aplica_como_anticipo(app, authenticated_client):
    """Control negativo: un pago normal no adquiere is_advance ni aplica después."""
    ids = _preparar(app)
    client = authenticated_client("admin")
    original_mode = app.config.get("MODO_ESCRITORIO")
    original_controls = app.config.get("INTERNAL_CONTROLS_ENFORCE")
    app.config["MODO_ESCRITORIO"] = False
    app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    try:
        payment_id = _pagar(client, ids, advance=None, amount="10")
        with app.app_context():
            database.session.remove()
            recargado = database.session.get(PaymentEntry, payment_id)
            assert recargado is not None
            assert recargado.is_advance is False
            assert recargado.unallocated_amount == Decimal("10")

        _aprobar(app, payment_id)
        with app.app_context():
            database.session.remove()
            with pytest.raises(ValueError, match="El pago no está marcado como anticipo"):
                apply_advance_to_invoice(
                    payment_id,
                    ids["factura"],
                    Decimal("10"),
                    date(2026, 5, 20),
                )
            references = database.session.scalars(database.select(PaymentReference).filter_by(payment_id=payment_id)).all()
            assert references == []
            factura = database.session.get(PurchaseInvoice, ids["factura"])
            assert factura is not None
            assert factura.outstanding_amount == Decimal("25")
    finally:
        with app.app_context():
            defaults = database.session.execute(database.select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
            defaults.supplier_advance_account_id = ids["previous_advance"]
            database.session.commit()
        app.config["MODO_ESCRITORIO"] = original_mode
        app.config["INTERNAL_CONTROLS_ENFORCE"] = original_controls
