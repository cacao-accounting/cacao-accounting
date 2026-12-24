"""#2704: el pago del saldo tras conciliar un anticipo no debe bloquearse por valor en libros.

En multilibro, la línea AP del pago del saldo se libera contra el valor en libros
de la factura en cada libro. El neteo del anticipo reduce ese valor en GL desde un
comprobante de diario vinculado al pago anticipado; si el prorrateo de pagos
previos lo ignora, el libro secundario (USD) liquida el total original y el guard
estricto AR/AP-GL bloquea la aprobación (diferencia exacta del anticipo/37).
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import select

from cacao_accounting.contabilidad.posting import submit_document
from cacao_accounting.database import (
    Accounts,
    Book,
    CompanyDefaultAccount,
    Currency,
    ExchangeRate,
    GLEntry,
    Party,
    PaymentEntry,
    PurchaseInvoice,
    User,
    database,
)
from cacao_accounting.document_flow.payment import apply_payment_reconciliation
from cacao_accounting.internal_control_service import audit_actor

FECHA = date(2026, 5, 15)


def _usd_book_and_rate() -> Book:
    """Garantiza un libro USD activo y tasa NIO->USD 1/37 para el escenario."""
    book = database.session.execute(select(Book).filter_by(entity="cacao", code="USDQA")).scalar_one_or_none()
    if book is None:
        if database.session.execute(select(Currency).filter_by(code="USD")).scalar_one_or_none() is None:
            database.session.add(Currency(code="USD", name="Dólar", decimals=2, active=True))
        book = Book(entity="cacao", code="USDQA", name="Libro USD QA2", status="activo", is_primary=False, currency="USD")
        database.session.add(book)
    for origin, destination, rate in (("USD", "NIO", Decimal("37")), ("NIO", "USD", Decimal("0.027027027"))):
        if (
            database.session.execute(
                select(ExchangeRate).filter_by(origin=origin, destination=destination, date=FECHA)
            ).scalar_one_or_none()
            is None
        ):
            database.session.add(ExchangeRate(origin=origin, destination=destination, rate=rate, date=FECHA))
    database.session.flush()
    return book


def _payment(company, party, *, amount, is_advance, admin) -> PaymentEntry:
    payment = PaymentEntry(
        company=company,
        payment_type="pay",
        party_type="supplier",
        party_id=party.id,
        posting_date=FECHA,
        document_date=FECHA,
        paid_amount=Decimal(amount),
        received_amount=Decimal(amount),
        currency="NIO",
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
        docstatus=0,
        is_advance=is_advance,
        document_no=f"P-{uuid4().hex[:8]}",
        created_by=admin.id,
    )
    database.session.add(payment)
    database.session.flush()
    return payment


def test_pago_del_saldo_no_se_bloquea_tras_conciliar_anticipo_multilibro(entorno_contable_aislado):
    """Factura 1000 NIO + anticipo 300 conciliado: el saldo de 700 aprueba y cierra AR/AP-GL."""
    app = entorno_contable_aislado.app
    with app.app_context():
        _usd_book_and_rate()
        s = database.session
        defaults = s.execute(select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
        advance = s.execute(select(Accounts).filter_by(entity="cacao", code="1201")).scalar_one_or_none()
        if advance is None:
            advance = Accounts(
                entity="cacao",
                code="1201",
                name="Anticipos a proveedores",
                classification="asset",
                account_type="supplier_advance",
                currency="NIO",
                group=False,
                active=True,
                enabled=True,
            )
            s.add(advance)
            s.flush()
        defaults.supplier_advance_account_id = advance.id
        defaults.apply_advances_automatically = True
        gain = s.execute(select(Accounts).filter_by(entity="cacao", code="5901")).scalar_one_or_none()
        if gain is None:
            gain = Accounts(
                entity="cacao",
                code="5901",
                name="Diferencia cambiaria",
                classification="expense",
                account_type="expense",
                currency="NIO",
                group=False,
                active=True,
                enabled=True,
            )
            s.add(gain)
            s.flush()
        defaults.exchange_gain_account_id = gain.id
        defaults.exchange_loss_account_id = gain.id
        supplier = s.execute(select(Party).filter_by(code="PRV001")).scalar_one()
        admin = s.execute(select(User).filter_by(user="admin")).scalar_one()
        expense = s.get(Accounts, defaults.default_expense)
        payable = s.get(Accounts, defaults.default_payable)
        bank = s.get(Accounts, defaults.default_bank)

        invoice = PurchaseInvoice(
            company="cacao",
            supplier_id=supplier.id,
            supplier_name=supplier.name,
            document_type="purchase_invoice",
            document_no=f"PI-{uuid4().hex[:8]}",
            posting_date=FECHA,
            document_date=FECHA,
            docstatus=0,
            grand_total=Decimal("1000"),
            outstanding_amount=Decimal("1000"),
            base_grand_total=Decimal("1000"),
            base_outstanding_amount=Decimal("1000"),
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            created_by=admin.id,
        )
        s.add(invoice)
        s.flush()
        from cacao_accounting.database import PurchaseInvoiceItem

        s.add(
            PurchaseInvoiceItem(
                purchase_invoice_id=invoice.id,
                item_code="ART01",
                item_name="Articulo",
                qty=Decimal("10"),
                uom="UND",
                qty_in_base_uom=Decimal("10"),
                rate=Decimal("100"),
                amount=Decimal("1000"),
                base_amount=Decimal("1000"),
                expense_account_id=expense.id,
            )
        )
        s.commit()

        anticipo = _payment("cacao", supplier, amount="300", is_advance=True, admin=admin)
        saldo = _payment("cacao", supplier, amount="700", is_advance=False, admin=admin)

        with audit_actor(admin.id, admin.name):
            submit_document(invoice)
            submit_document(anticipo)
            apply_payment_reconciliation(
                company="cacao",
                party_type="supplier",
                party_id=str(supplier.id),
                allocation_date=FECHA,
                lines=[
                    {
                        "payment_id": anticipo.id,
                        "flow_source_type": "purchase_invoice",
                        "reference_id": invoice.id,
                        "allocated_amount": "300",
                        "payment_amount": "300",
                    }
                ],
            )
            s.commit()
            # El pago del saldo debe aprobarse sin violar AR/AP-GL en el libro USD.
            # La UI persiste la asignación (PaymentReference + DocumentRelation) en el borrador.
            from cacao_accounting.database import DocumentRelation, PaymentReference

            reference = PaymentReference(
                payment_id=saldo.id,
                reference_type="purchase_invoice",
                flow_source_type="purchase_invoice",
                reference_id=invoice.id,
                reference_document_no=invoice.document_no,
                reference_date=FECHA,
                party_type="supplier",
                party_id=str(supplier.id),
                company="cacao",
                currency="NIO",
                total_amount=Decimal("1000"),
                outstanding_amount=Decimal("700"),
                outstanding_amount_after=Decimal("0"),
                allocated_amount=Decimal("700"),
                payment_currency="NIO",
                payment_amount=Decimal("700"),
                payment_exchange_rate=Decimal("1"),
                exchange_rate=Decimal("1"),
                difference_amount=Decimal("0"),
                allocation_date=FECHA,
                discount_amount=Decimal("0"),
                gain_loss_amount=Decimal("0"),
            )
            s.add(reference)
            s.flush()
            s.add(
                DocumentRelation(
                    source_type="purchase_invoice",
                    source_id=invoice.id,
                    target_type="payment_entry",
                    target_id=saldo.id,
                    target_item_id=reference.id,
                    company="cacao",
                    qty=Decimal("1"),
                    amount=Decimal("700"),
                    relation_type="payment",
                    status="active",
                )
            )
            submit_document(saldo)
            s.commit()

        assert s.get(PurchaseInvoice, invoice.id).outstanding_amount == Decimal("0")
        usd_book = s.execute(select(Book).filter_by(entity="cacao", code="USDQA")).scalar_one()
        linea_pago = (
            s.execute(
                select(GLEntry).where(
                    GLEntry.voucher_type == "payment_entry",
                    GLEntry.voucher_id == saldo.id,
                    GLEntry.ledger_id == usd_book.id,
                    GLEntry.account_id == payable.id,
                )
            )
            .scalars()
            .all()
        )
        assert linea_pago, "el pago del saldo no publicó línea AP en el libro USD"
        # 700 NIO / 37 = 18.92 USD (no 27.03, que sería el total original de la factura)
        assert Decimal(str(linea_pago[0].debit)) == Decimal("18.92"), linea_pago[0].debit
        assert Decimal(str(s.get(PaymentEntry, anticipo.id).unallocated_amount)) == Decimal("0")

        from cacao_accounting.contabilidad.arap_gl_reconciliation import reconcile_arap_to_gl

        result = reconcile_arap_to_gl(
            company="cacao", party_type="supplier", party_id=str(supplier.id), as_of_date=FECHA, mode="strict"
        )
        assert result.is_balanced, result.message
        assert bank is not None
