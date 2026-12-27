# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1495: un anticipo solo se aplica a la factura de su dirección.

Un pago a proveedor no puede aplicarse a una cuenta por cobrar de cliente
ni un cobro de cliente a una cuenta por pagar; además, el documento debe
ser una factura estándar y no una nota del mismo modelo.
"""

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import select

from cacao_accounting.database import (
    ARAPLedgerBookEntry,
    ARAPLedgerEntry,
    ARAPOpenItem,
    Accounts,
    Book,
    DocumentRelation,
    Entity,
    GLEntry,
    Party,
    PaymentEntry,
    PaymentReference,
    PurchaseInvoice,
    SalesInvoice,
    database,
)
from cacao_accounting.contabilidad.arap_ledger_service import _add_book_entry
from cacao_accounting.document_flow.payment import apply_advance_to_invoice
from cacao_accounting.document_flow.service import DocumentFlowError

FECHA = date(2026, 5, 15)


def _seed_opening(company, party_type, party_id, ledger_type, document_type, document_id, document_no, amount):
    account_code = "1105" if ledger_type == "AR" else "2101"
    account_id = str(database.session.execute(select(Accounts.id).filter_by(entity=company, code=account_code)).scalar_one())
    book = database.session.execute(select(Book).filter_by(entity=company, status="activo")).scalars().first()
    ledger = ARAPLedgerEntry(
        company=company,
        ledger_type=ledger_type,
        party_type=party_type,
        party_id=party_id,
        document_type=document_type,
        document_id=document_id,
        document_no=document_no,
        economic_line_id=document_id,
        posting_date=FECHA,
        event_type="opening",
        currency="NIO",
        document_amount=amount,
        voucher_type=document_type,
        voucher_id=document_id,
    )
    database.session.add(ledger)
    database.session.flush()
    accounting_sign = amount if ledger_type == "AR" else -amount
    gl_entry = GLEntry(
        company=company,
        ledger_id=book.id,
        account_id=account_id,
        party_type=party_type,
        party_id=party_id,
        posting_date=FECHA,
        voucher_type=document_type,
        voucher_id=document_id,
        debit=max(accounting_sign, Decimal("0")),
        credit=max(-accounting_sign, Decimal("0")),
    )
    database.session.add(gl_entry)
    database.session.flush()
    _add_book_entry(ledger, book=book, amount=amount, gl_entry=gl_entry)
    database.session.add(
        ARAPOpenItem(
            company=company,
            ledger_type=ledger_type,
            party_type=party_type,
            party_id=party_id,
            account_id=account_id,
            document_type=document_type,
            document_id=document_id,
            economic_line_id=document_id,
            posting_date=FECHA,
            currency="NIO",
            original_amount=abs(amount),
            unallocated_amount=abs(amount),
            direction="debit" if amount > 0 else "credit",
            status="open",
        )
    )
    database.session.flush()


def _parties() -> tuple[str, str]:
    """Devuelve cliente y proveedor del escenario."""
    customer_id = str(database.session.execute(select(Party.id).filter_by(code="CLI001")).scalar_one())
    supplier_id = str(database.session.execute(select(Party.id).filter_by(code="PRV001")).scalar_one())
    return customer_id, supplier_id


def _sales_invoice(customer_id: str, document_type: str = "sales_invoice") -> SalesInvoice:
    """Crea una factura de venta publicada por 100."""
    invoice = SalesInvoice(
        company="cacao",
        customer_id=customer_id,
        document_type=document_type,
        document_no=f"FAC-1495-{document_type}-{uuid4().hex[:6]}",
        posting_date=FECHA,
        docstatus=1,
        total=Decimal("100"),
        grand_total=Decimal("100"),
        base_total=Decimal("100"),
        base_grand_total=Decimal("100"),
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
    )
    database.session.add(invoice)
    database.session.flush()
    return invoice


def _purchase_invoice(supplier_id: str) -> PurchaseInvoice:
    """Crea una factura de compra publicada por 100."""
    invoice = PurchaseInvoice(
        company="cacao",
        supplier_id=supplier_id,
        document_type="purchase_invoice",
        document_no=f"FAC-1495-COMPRA-{uuid4().hex[:6]}",
        posting_date=FECHA,
        docstatus=1,
        total=Decimal("100"),
        grand_total=Decimal("100"),
        base_total=Decimal("100"),
        base_grand_total=Decimal("100"),
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
    )
    database.session.add(invoice)
    database.session.flush()
    return invoice


def _payment(payment_type: str, party_type: str, party_id: str, *, company: str = "cacao") -> PaymentEntry:
    """Crea un anticipo aprobado por 100."""
    payment = PaymentEntry(
        company=company,
        payment_type=payment_type,
        party_type=party_type,
        party_id=party_id,
        posting_date=FECHA,
        paid_amount=Decimal("100"),
        received_amount=Decimal("100"),
        currency="NIO",
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
        docstatus=1,
        is_advance=True,
        document_no=f"ADV-1495-{payment_type}-{party_type}",
    )
    database.session.add(payment)
    database.session.flush()
    return payment


def _allocation_evidence_counts(payment_id: str, invoice_id: str) -> tuple[int, int, int, int]:
    """Count allocation, relation, subledger, and GL evidence for an operation."""
    references = database.session.execute(select(PaymentReference.id).filter_by(payment_id=payment_id)).scalars().all()
    relations = (
        database.session.execute(select(DocumentRelation.id).filter_by(target_type="payment_entry", target_id=payment_id))
        .scalars()
        .all()
    )
    document_ids = [payment_id, invoice_id]
    subledger_entries = (
        database.session.execute(select(ARAPLedgerEntry.id).where(ARAPLedgerEntry.document_id.in_(document_ids)))
        .scalars()
        .all()
    )
    gl_entries = database.session.execute(select(GLEntry.id).where(GLEntry.voucher_id.in_(document_ids))).scalars().all()
    return len(references), len(relations), len(subledger_entries), len(gl_entries)


def test_pago_a_proveedor_no_se_aplica_a_factura_de_venta(entorno_contable_aislado):
    """La dirección 'pay' se rechaza contra una cuenta por cobrar."""
    app = entorno_contable_aislado.app
    with app.app_context():
        customer_id, supplier_id = _parties()
        invoice = _sales_invoice(customer_id)
        payment = _payment("pay", "supplier", supplier_id)

        with pytest.raises(DocumentFlowError, match="tipo de pago"):
            apply_advance_to_invoice(payment.id, invoice.id, Decimal("25"), FECHA)
        assert _allocation_evidence_counts(payment.id, invoice.id) == (0, 0, 0, 0)


def test_cobro_de_cliente_no_se_aplica_a_factura_de_compra(entorno_contable_aislado):
    """La dirección 'receive' se rechaza contra una cuenta por pagar."""
    app = entorno_contable_aislado.app
    with app.app_context():
        customer_id, supplier_id = _parties()
        invoice = _purchase_invoice(supplier_id)
        payment = _payment("receive", "customer", customer_id)

        with pytest.raises(DocumentFlowError, match="tipo de pago"):
            apply_advance_to_invoice(payment.id, invoice.id, Decimal("25"), FECHA)
        assert _allocation_evidence_counts(payment.id, invoice.id) == (0, 0, 0, 0)


def test_tipo_de_tercero_debe_coincidir_con_la_factura(entorno_contable_aislado):
    """Un cobro con party_type supplier no se acepta contra una venta."""
    app = entorno_contable_aislado.app
    with app.app_context():
        customer_id, supplier_id = _parties()
        invoice = _sales_invoice(customer_id)
        payment = _payment("receive", "supplier", supplier_id)

        with pytest.raises(DocumentFlowError, match="tipo de tercero"):
            apply_advance_to_invoice(payment.id, invoice.id, Decimal("25"), FECHA)
        assert _allocation_evidence_counts(payment.id, invoice.id) == (0, 0, 0, 0)


def test_anticipo_y_factura_deben_pertenecer_a_la_misma_compania(entorno_contable_aislado):
    """Un anticipo de otra compañía no puede aplicarse a la factura."""
    app = entorno_contable_aislado.app
    with app.app_context():
        customer_id, _supplier_id = _parties()
        if database.session.get(Entity, "alpha") is None:
            database.session.add(
                Entity(
                    code="alpha",
                    name="Alpha",
                    company_name="Alpha Company",
                    tax_id="ADV-1495-ALPHA",
                    currency="NIO",
                    enabled=True,
                    status="default",
                )
            )
            database.session.flush()
        invoice = _sales_invoice(customer_id)
        payment = _payment("receive", "customer", customer_id, company="alpha")

        with pytest.raises(DocumentFlowError, match="companias distintas"):
            apply_advance_to_invoice(payment.id, invoice.id, Decimal("25"), FECHA)
        assert _allocation_evidence_counts(payment.id, invoice.id) == (0, 0, 0, 0)


def test_anticipo_debe_pertenecer_al_mismo_cliente_de_la_factura(entorno_contable_aislado):
    """Dos clientes de la misma clase no pueden compartir una aplicación."""
    app = entorno_contable_aislado.app
    with app.app_context():
        customer_id, _supplier_id = _parties()
        otro_cliente = Party(code=f"CLI-1495-{uuid4().hex[:6]}", name="Otro cliente", is_customer=True)
        database.session.add(otro_cliente)
        database.session.flush()
        invoice = _sales_invoice(customer_id)
        payment = _payment("receive", "customer", otro_cliente.id)

        with pytest.raises(DocumentFlowError, match="pertenece a otro tercero"):
            apply_advance_to_invoice(payment.id, invoice.id, Decimal("25"), FECHA)
        assert _allocation_evidence_counts(payment.id, invoice.id) == (0, 0, 0, 0)


@pytest.mark.parametrize(
    ("payment_type", "party_type", "invoice_kind"),
    [("receive", "customer", "sales"), ("pay", "supplier", "purchase")],
)
def test_direcciones_validas_conservan_el_flujo(entorno_contable_aislado, payment_type, party_type, invoice_kind):
    """Los emparejamientos correctos siguen devolviendo el saldo posterior."""
    app = entorno_contable_aislado.app
    with app.app_context():
        customer_id, supplier_id = _parties()
        if invoice_kind == "sales":
            invoice = _sales_invoice(customer_id)
            party_id = customer_id
        else:
            invoice = _purchase_invoice(supplier_id)
            party_id = supplier_id
        payment = _payment(payment_type, party_type, party_id)
        inv_type = "sales_invoice" if invoice_kind == "sales" else "purchase_invoice"
        ledger_type = "AR" if invoice_kind == "sales" else "AP"
        inv_amount = Decimal("100") if ledger_type == "AR" else Decimal("100")
        pay_amount = Decimal("-100") if ledger_type == "AR" else Decimal("-100")
        _seed_opening("cacao", party_type, party_id, ledger_type, inv_type, str(invoice.id), invoice.document_no, inv_amount)
        _seed_opening(
            "cacao", party_type, party_id, ledger_type, "payment_entry", str(payment.id), payment.document_no, pay_amount
        )

        reference = apply_advance_to_invoice(payment.id, invoice.id, Decimal("25"), FECHA)

        expected_reference_type = "sales_invoice" if invoice_kind == "sales" else "purchase_invoice"
        assert reference.reference_type == expected_reference_type
        assert reference.party_id == party_id
        assert reference.outstanding_amount == Decimal("100")
        assert reference.outstanding_amount_after == Decimal("75")
        assert reference.allocated_amount == Decimal("25")
        assert reference.payment_amount == Decimal("25")
        relation = database.session.execute(
            select(DocumentRelation).filter_by(target_item_id=reference.id, target_type="payment_entry", target_id=payment.id)
        ).scalar_one()
        assert relation.status == "active"


def test_carga_de_anticipo_rechaza_notas_del_modelo(entorno_contable_aislado):
    """Una nota de crédito no se trata como factura estándar."""
    app = entorno_contable_aislado.app
    with app.app_context():
        customer_id, _supplier_id = _parties()
        note = _sales_invoice(customer_id, document_type="sales_credit_note")
        payment = _payment("receive", "customer", customer_id)

        with pytest.raises(DocumentFlowError, match="subtipo"):
            apply_advance_to_invoice(payment.id, note.id, Decimal("25"), FECHA)
        assert _allocation_evidence_counts(payment.id, note.id) == (0, 0, 0, 0)


def test_anticipo_ignora_referencia_huérfana_al_medir_remanente(entorno_contable_aislado):
    """Una referencia sin relación no reduce la capacidad disponible del anticipo."""
    app = entorno_contable_aislado.app
    with app.app_context():
        customer_id, _supplier_id = _parties()
        orphan_invoice = _sales_invoice(customer_id)
        invoice = _sales_invoice(customer_id)
        payment = _payment("receive", "customer", customer_id)
        _seed_opening(
            "cacao",
            "customer",
            customer_id,
            "AR",
            "sales_invoice",
            str(orphan_invoice.id),
            orphan_invoice.document_no,
            Decimal("100"),
        )
        _seed_opening(
            "cacao", "customer", customer_id, "AR", "sales_invoice", str(invoice.id), invoice.document_no, Decimal("100")
        )
        _seed_opening(
            "cacao", "customer", customer_id, "AR", "payment_entry", str(payment.id), payment.document_no, Decimal("-100")
        )
        database.session.add(
            PaymentReference(
                payment_id=payment.id,
                reference_type="sales_invoice",
                reference_id=orphan_invoice.id,
                reference_document_no=orphan_invoice.document_no,
                allocated_amount=Decimal("80"),
                payment_amount=Decimal("80"),
                party_type="customer",
                party_id=customer_id,
                company="cacao",
                currency="NIO",
            )
        )
        database.session.flush()

        allocation = apply_advance_to_invoice(payment.id, invoice.id, Decimal("25"), FECHA)

        assert allocation.outstanding_amount == Decimal("100")
        assert allocation.outstanding_amount_after == Decimal("75")
        assert allocation.payment_amount == Decimal("25")
        evidence = _allocation_evidence_counts(payment.id, invoice.id)
        assert evidence[0:2] == (2, 1)
        assert evidence[2] > 0


def test_anticipo_descuenta_referencia_con_relacion_activa(entorno_contable_aislado):
    """La capacidad solo se reduce cuando existe la relación canónica activa."""
    app = entorno_contable_aislado.app
    with app.app_context():
        customer_id, _supplier_id = _parties()
        invoice = _sales_invoice(customer_id)
        payment = _payment("receive", "customer", customer_id)
        reference = PaymentReference(
            payment_id=payment.id,
            reference_type="sales_invoice",
            reference_id=invoice.id,
            allocated_amount=Decimal("80"),
            payment_amount=Decimal("80"),
            party_type="customer",
            party_id=customer_id,
            company="cacao",
            currency="NIO",
        )
        database.session.add(reference)
        database.session.flush()
        database.session.add(
            DocumentRelation(
                source_type="sales_invoice",
                source_id=invoice.id,
                target_type="payment_entry",
                target_id=str(payment.id),
                target_item_id=str(reference.id),
                company="cacao",
                qty=Decimal("80"),
                amount=Decimal("80"),
                relation_type="payment_allocation",
                status="active",
            )
        )
        database.session.flush()

        before = _allocation_evidence_counts(payment.id, invoice.id)
        with pytest.raises(DocumentFlowError, match="remanente del anticipo"):
            apply_advance_to_invoice(payment.id, invoice.id, Decimal("25"), FECHA)
        assert before == (1, 1, 0, 0)
        assert _allocation_evidence_counts(payment.id, invoice.id) == before
