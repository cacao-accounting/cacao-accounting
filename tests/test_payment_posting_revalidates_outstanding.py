# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Al contabilizar un pago se revalida el saldo de cada documento destino.

Un borrador obsoleto se rechaza sin convertir silenciosamente su aplicación
en un anticipo. Los anticipos explícitos mantienen su comportamiento.
"""

# pylint: disable=duplicate-code

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from cacao_accounting.approval_engine import approved_execution
from cacao_accounting.contabilidad.arap_gl_reconciliation import reconcile_arap_to_gl
from cacao_accounting.contabilidad.posting_service import (
    PostingError,
    post_document_to_gl,
    submit_document,
)
from cacao_accounting.database import (
    ARAPLedgerBookEntry,
    ARAPLedgerEntry,
    Accounts,
    Bank,
    BankAccount,
    Book,
    CompanyDefaultAccount,
    CompanyParty,
    DocumentRelation,
    ExchangeRate,
    GLEntry,
    Party,
    PaymentEntry,
    PaymentReference,
    PaymentTerms,
    PurchaseInvoice,
    SalesInvoice,
    User,
    database,
)
from cacao_accounting.internal_control_service import audit_actor

FECHA = date(2026, 5, 15)


def _advance_accounts() -> tuple[str, str]:
    """Crea las cuentas de anticipo de cliente y proveedor del escenario."""
    accounts = {}
    for code, name, account_type in (
        ("1201", "Anticipos de clientes", "customer_advance"),
        ("2201", "Anticipos a proveedores", "supplier_advance"),
    ):
        existing = database.session.execute(select(Accounts.id).filter_by(entity="cacao", code=code)).scalar_one_or_none()
        if existing is None:
            account = Accounts(
                entity="cacao",
                code=code,
                name=name,
                classification="asset" if account_type == "customer_advance" else "liability",
                account_type=account_type,
                group=False,
                active=True,
                enabled=True,
            )
            database.session.add(account)
            database.session.flush()
            existing = account.id
        accounts[account_type] = str(existing)
    defaults = database.session.execute(select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
    defaults.customer_advance_account_id = accounts["customer_advance"]
    defaults.supplier_advance_account_id = accounts["supplier_advance"]
    return accounts["customer_advance"], accounts["supplier_advance"]


def _bank_account(currency: str = "NIO") -> str:
    """Crea una cuenta bancaria con su cuenta GL."""
    bank = Bank(name="Banco Revalidación", is_active=True)
    database.session.add(bank)
    database.session.flush()
    gl_account = database.session.execute(select(Accounts).filter_by(entity="cacao", code="1102")).scalar_one()
    gl_account.currency = currency
    gl_account_id = gl_account.id
    account = BankAccount(
        bank_id=bank.id,
        company="cacao",
        account_name="Cuenta Revalidación",
        account_no="REV-1140",
        currency=currency,
        gl_account_id=gl_account_id,
    )
    database.session.add(account)
    database.session.flush()
    return str(account.id)


def _invoice(
    model,
    party_field: str,
    party_id: str,
    number: str,
    total: Decimal,
    *,
    currency: str = "NIO",
    exchange_rate: Decimal = Decimal("1"),
):
    """Crea una factura publicada con apertura canónica en AR/AP."""
    base_total = (total * exchange_rate).quantize(Decimal("0.0001"))
    invoice = model(
        company="cacao",
        **{party_field: party_id},
        document_no=number,
        document_type="sales_invoice" if model is SalesInvoice else "purchase_invoice",
        posting_date=FECHA,
        docstatus=1,
        status="open",
        total=total,
        grand_total=total,
        base_total=base_total,
        base_grand_total=base_total,
        transaction_currency=currency,
        base_currency="NIO",
        exchange_rate=exchange_rate,
    )
    database.session.add(invoice)
    database.session.flush()
    database.session.add(
        ARAPLedgerEntry(
            company="cacao",
            ledger_type="AR" if model is SalesInvoice else "AP",
            party_type="customer" if model is SalesInvoice else "supplier",
            party_id=party_id,
            document_type=invoice.document_type,
            document_id=str(invoice.id),
            document_no=number,
            posting_date=FECHA,
            event_type="opening",
            currency=currency,
            document_amount=total,
        )
    )
    database.session.flush()
    return invoice


def _payment(
    bank_account_id: str,
    invoice,
    amount: Decimal,
    number: str,
    *,
    payment_amount: Decimal | None = None,
    currency: str = "NIO",
    payment_rate: Decimal = Decimal("1"),
    **reference_values,
) -> str:
    """Crea un pago en borrador que aplica el monto indicado a la factura."""
    is_sales = isinstance(invoice, SalesInvoice)
    party_type = "customer" if is_sales else "supplier"
    party_id = str(invoice.customer_id if is_sales else invoice.supplier_id)
    base_amount = (amount * payment_rate).quantize(Decimal("0.0001"))
    document = PaymentEntry(
        company="cacao",
        payment_type="receive" if is_sales else "pay",
        party_type=party_type,
        party_id=party_id,
        bank_account_id=bank_account_id,
        posting_date=date(2026, 5, 20),
        paid_amount=amount,
        received_amount=amount,
        base_paid_amount=base_amount,
        base_received_amount=base_amount,
        currency=currency,
        transaction_currency=currency,
        base_currency="NIO",
        exchange_rate=payment_rate,
        docstatus=0,
        document_no=number,
    )
    database.session.add(document)
    database.session.flush()
    reference = PaymentReference(
        payment_id=document.id,
        reference_type=str(invoice.document_type),
        reference_id=str(invoice.id),
        reference_document_no=invoice.document_no,
        reference_date=FECHA,
        allocated_amount=amount,
        payment_amount=payment_amount if payment_amount is not None else amount,
        total_amount=invoice.grand_total,
        outstanding_amount=invoice.grand_total,
        outstanding_amount_after=(invoice.grand_total - amount).quantize(Decimal("0.0001")),
        party_type=party_type,
        party_id=party_id,
        company="cacao",
        currency=invoice.transaction_currency,
        payment_currency=currency,
        **reference_values,
    )
    database.session.add(reference)
    database.session.flush()
    database.session.add(
        DocumentRelation(
            source_type=str(invoice.document_type),
            source_id=str(invoice.id),
            target_type="payment_entry",
            target_id=str(document.id),
            target_item_id=str(reference.id),
            company="cacao",
            qty=Decimal("1"),
            amount=amount,
            relation_type="payment_allocation",
            status="active",
        )
    )
    database.session.flush()
    return str(document.id)


def _post(payment_id: str) -> None:
    """Contabiliza GL y AR/AP del pago con el actor de auditoría del escenario."""
    payment = database.session.get(PaymentEntry, payment_id)
    payment.docstatus = 1
    admin_id = str(database.session.execute(select(User.id).filter_by(user="admin")).scalar_one())
    with audit_actor(admin_id, "Admin"), approved_execution(payment, admin_id):
        post_document_to_gl(payment)
    database.session.commit()


def _amounts_by_book(payment_id: str, account_id: str, column) -> list[Decimal]:
    """Suma débitos o créditos GL del pago contra una cuenta, por libro."""
    rows = database.session.execute(
        select(GLEntry.ledger_id, func.coalesce(func.sum(column), Decimal("0")))
        .where(GLEntry.voucher_id == payment_id, GLEntry.account_id == account_id)
        .group_by(GLEntry.ledger_id)
    ).all()
    return [Decimal(str(value)) for _, value in rows]


def test_posting_refresca_cache_de_facturas_referenciadas(entorno_contable_aislado):
    """#2416: aprobar el pago deja la cache de la factura en su saldo canónico."""
    app = entorno_contable_aislado.app
    with app.app_context():
        _advance_accounts()
        bank_account_id = _bank_account()
        supplier_id = str(database.session.execute(select(Party.id).filter_by(code="PRV001")).scalar_one())
        invoice = _invoice(PurchaseInvoice, "supplier_id", supplier_id, "PI-2416-CACHE", Decimal("100"))
        invoice.outstanding_amount = Decimal("100")
        invoice.base_outstanding_amount = Decimal("100")
        _seed_invoice_gl_and_books(invoice, supplier_id)
        payment_id = _payment(bank_account_id, invoice, Decimal("40"), "PAY-2416-CACHE")

        assert invoice.outstanding_amount == Decimal("100")
        _post(payment_id)
        database.session.expire_all()

        refreshed = database.session.get(PurchaseInvoice, invoice.id)
        assert refreshed is not None
        assert refreshed.outstanding_amount == Decimal("60.0000")
        assert refreshed.base_outstanding_amount == Decimal("60.0000")


def test_pago_no_publica_si_falta_el_motor(entorno_contable_aislado, monkeypatch):
    """Una aprobación sin resultado del motor deja el pago en borrador y sin GL."""
    from cacao_accounting.contabilidad import posting_service

    app = entorno_contable_aislado.app
    with app.app_context():
        _advance_accounts()
        bank_account_id = _bank_account()
        supplier_id = str(database.session.execute(select(Party.id).filter_by(code="PRV001")).scalar_one())
        invoice = _invoice(PurchaseInvoice, "supplier_id", supplier_id, "PI-ENGINE-REQUIRED", Decimal("100"))
        payment_id = _payment(bank_account_id, invoice, Decimal("40"), "PAY-ENGINE-REQUIRED")
        database.session.commit()
        payment = database.session.get(PaymentEntry, payment_id)
        admin_id = str(database.session.execute(select(User.id).filter_by(user="admin")).scalar_one())
        monkeypatch.setattr(posting_service, "_post_with_calculation_engine_payload", lambda *_args, **_kwargs: None)

        with audit_actor(admin_id, "Admin"), approved_execution(payment, admin_id):
            with pytest.raises(PostingError, match="contexto contable"):
                submit_document(payment)

        database.session.expire_all()
        assert database.session.get(PaymentEntry, payment_id).docstatus == 0
        assert database.session.scalar(select(func.count(GLEntry.id)).where(GLEntry.voucher_id == payment_id)) == 0
        assert ARAPLedgerEntry.document_balance("purchase_invoice", str(invoice.id)) == Decimal("100")


def test_descuento_manual_se_revalida_al_cambiar_la_fecha(entorno_contable_aislado):
    """Un descuento válido deja de ser elegible después del plazo pactado."""
    from cacao_accounting.document_flow.payment import validate_payment_references_for_posting

    with entorno_contable_aislado.app.app_context():
        bank_account_id = _bank_account()
        supplier_id = str(database.session.execute(select(Party.id).filter_by(code="PRV001")).scalar_one())
        terms = PaymentTerms(name="Pronto pago #2570", discount_days=10, discount_percent=Decimal("2"))
        database.session.add(terms)
        database.session.flush()
        company_party = database.session.execute(
            select(CompanyParty).filter_by(company="cacao", party_id=supplier_id)
        ).scalar_one()
        company_party.payment_terms_id = terms.id
        invoice = _invoice(PurchaseInvoice, "supplier_id", supplier_id, "PI-DISCOUNT-2570", Decimal("100"))
        payment_id = _payment(bank_account_id, invoice, Decimal("100"), "PAY-DISCOUNT-2570", discount_amount=Decimal("2"))
        payment = database.session.get(PaymentEntry, payment_id)
        validate_payment_references_for_posting(payment)

        payment.posting_date = date(2026, 5, 30)
        with pytest.raises(ValueError, match="descuento por pronto pago"):
            validate_payment_references_for_posting(payment)
        assert database.session.scalar(select(func.count(GLEntry.id)).where(GLEntry.voucher_id == payment_id)) == 0


def test_segundo_pago_obsoleto_se_rechaza_sin_generar_anticipo(entorno_contable_aislado):
    """Dos borradores de 100: el segundo no se contabiliza tras liquidar el primero."""
    app = entorno_contable_aislado.app
    with app.app_context():
        _advance_accounts()
        bank_account_id = _bank_account()
        supplier_id = str(database.session.execute(select(Party.id).filter_by(code="PRV001")).scalar_one())
        invoice = _invoice(PurchaseInvoice, "supplier_id", supplier_id, "PI-1140", Decimal("100"))
        first = _payment(bank_account_id, invoice, Decimal("100"), "PAY-1140-1")
        second = _payment(bank_account_id, invoice, Decimal("100"), "PAY-1140-2")

        _post(first)
        with pytest.raises(PostingError, match="excede el saldo pendiente"):
            _post(second)
        database.session.rollback()

        assert ARAPLedgerEntry.document_balance("purchase_invoice", str(invoice.id)) == Decimal("0")
        assert ARAPLedgerEntry.document_balance("payment_entry", first) == Decimal("0")
        assert ARAPLedgerEntry.document_balance("payment_entry", second) == Decimal("0")
        assert database.session.scalar(select(func.count(GLEntry.id)).where(GLEntry.voucher_id == second)) == 0
        reference = database.session.execute(select(PaymentReference).filter_by(payment_id=second)).scalar_one()
        assert reference.allocated_amount == Decimal("100.0000")


def test_cobro_obsoleto_de_cliente_se_rechaza_sin_anticipo(entorno_contable_aislado):
    """El cobro obsoleto se rechaza también para clientes."""
    app = entorno_contable_aislado.app
    with app.app_context():
        _advance_accounts()
        bank_account_id = _bank_account()
        customer_id = str(database.session.execute(select(Party.id).filter_by(code="CLI001")).scalar_one())
        invoice = _invoice(SalesInvoice, "customer_id", customer_id, "SI-1140", Decimal("100"))
        first = _payment(bank_account_id, invoice, Decimal("100"), "REC-1140-1")
        second = _payment(bank_account_id, invoice, Decimal("100"), "REC-1140-2")

        _post(first)
        with pytest.raises(PostingError, match="excede el saldo pendiente"):
            _post(second)
        database.session.rollback()

        assert ARAPLedgerEntry.document_balance("sales_invoice", str(invoice.id)) == Decimal("0")
        assert ARAPLedgerEntry.document_balance("payment_entry", second) == Decimal("0")
        assert database.session.scalar(select(func.count(GLEntry.id)).where(GLEntry.voucher_id == second)) == 0


def test_pago_con_excedente_desde_el_borrador_separa_anticipo(entorno_contable_aislado):
    """Un pago de 150 con aplicación explícita de 100 deja 50 como anticipo."""
    app = entorno_contable_aislado.app
    with app.app_context():
        _, supplier_advance = _advance_accounts()
        bank_account_id = _bank_account()
        supplier_id = str(database.session.execute(select(Party.id).filter_by(code="PRV001")).scalar_one())
        invoice = _invoice(PurchaseInvoice, "supplier_id", supplier_id, "PI-1140-EXC", Decimal("100"))
        payment = _payment(bank_account_id, invoice, Decimal("150"), "PAY-1140-EXC")
        reference = database.session.execute(select(PaymentReference).filter_by(payment_id=payment)).scalar_one()
        reference.allocated_amount = Decimal("100")
        reference.payment_amount = Decimal("100")
        relation = database.session.execute(select(DocumentRelation).filter_by(target_id=payment)).scalar_one()
        relation.amount = Decimal("100")

        _post(payment)

        assert ARAPLedgerEntry.document_balance("purchase_invoice", str(invoice.id)) == Decimal("0")
        assert ARAPLedgerEntry.document_balance("payment_entry", payment) == Decimal("-50.0000")
        advance_debits = _amounts_by_book(payment, supplier_advance, GLEntry.debit)
        assert advance_debits and all(value == Decimal("50.0000") for value in advance_debits)


def _seed_invoice_gl_and_books(invoice: PurchaseInvoice, supplier_id: str) -> list[str]:
    """Siembra GL y evidencia por libro de la factura para conciliar con AR/AP."""
    payable_id = str(database.session.execute(select(Accounts.id).filter_by(entity="cacao", code="2101")).scalar_one())
    expense_id = str(database.session.execute(select(Accounts.id).filter_by(entity="cacao", code="5101")).scalar_one())
    opening = database.session.execute(
        select(ARAPLedgerEntry).where(
            ARAPLedgerEntry.document_type == "purchase_invoice",
            ARAPLedgerEntry.document_id == str(invoice.id),
            ARAPLedgerEntry.event_type == "opening",
        )
    ).scalar_one()
    books = database.session.execute(select(Book).where(Book.entity == "cacao", Book.status == "activo")).scalars().all()
    for book in books:
        book_currency = book.currency or "NIO"
        rate = Decimal("1") if invoice.transaction_currency == book_currency else invoice.exchange_rate
        book_amount = (invoice.grand_total * rate).quantize(Decimal("0.0001"))
        database.session.add(
            ARAPLedgerBookEntry(
                ledger_entry_id=opening.id,
                ledger_id=book.id,
                posting_date=FECHA,
                document_currency=invoice.transaction_currency,
                book_currency=book_currency,
                document_amount=invoice.grand_total,
                book_amount=book_amount,
                exchange_rate=rate,
                debit=Decimal("0"),
                credit=book_amount,
                account_id=payable_id,
                account_code="2101",
            )
        )
        database.session.add_all(
            [
                GLEntry(
                    company="cacao",
                    ledger_id=book.id,
                    account_id=payable_id,
                    account_code="2101",
                    debit=Decimal("0"),
                    credit=book_amount,
                    debit_in_account_currency=Decimal("0"),
                    credit_in_account_currency=invoice.grand_total,
                    account_currency=invoice.transaction_currency,
                    company_currency=book_currency,
                    exchange_rate=rate,
                    party_type="supplier",
                    party_id=supplier_id,
                    posting_date=FECHA,
                    voucher_type="purchase_invoice",
                    voucher_id=str(invoice.id),
                    document_no=invoice.document_no,
                ),
                GLEntry(
                    company="cacao",
                    ledger_id=book.id,
                    account_id=expense_id,
                    account_code="5101",
                    debit=book_amount,
                    credit=Decimal("0"),
                    debit_in_account_currency=invoice.grand_total,
                    credit_in_account_currency=Decimal("0"),
                    account_currency=invoice.transaction_currency,
                    company_currency=book_currency,
                    exchange_rate=rate,
                    posting_date=FECHA,
                    voucher_type="purchase_invoice",
                    voucher_id=str(invoice.id),
                    document_no=invoice.document_no,
                ),
            ]
        )
    database.session.flush()
    return [str(book.id) for book in books]


def test_rechazo_de_sobreasignacion_preserva_descuento_y_snapshots(entorno_contable_aislado):
    """El descuento y sus snapshots no se reescriben al rechazar una aplicación obsoleta."""
    from cacao_accounting.document_flow.payment import validate_payment_references_for_posting

    app = entorno_contable_aislado.app
    with app.app_context():
        _, _supplier_advance = _advance_accounts()
        bank_account_id = _bank_account()
        supplier_id = str(database.session.execute(select(Party.id).filter_by(code="PRV001")).scalar_one())
        invoice = _invoice(PurchaseInvoice, "supplier_id", supplier_id, "PI-2392-DESC", Decimal("50"))
        payment_id = _payment(
            bank_account_id,
            invoice,
            Decimal("100"),
            "PAY-2392-2",
            discount_amount=Decimal("10"),
            difference_amount=Decimal("10"),
            payment_amount=Decimal("90"),
            base_allocated_amount=Decimal("100"),
            base_payment_amount=Decimal("90"),
            fx_difference_amount=Decimal("0"),
            exchange_rate=Decimal("1"),
            payment_exchange_rate=Decimal("1"),
        )
        payment = database.session.get(PaymentEntry, payment_id)

        with pytest.raises(ValueError, match="excede el saldo pendiente"):
            validate_payment_references_for_posting(payment)

        reference = database.session.execute(select(PaymentReference).filter_by(payment_id=payment_id)).scalar_one()
        assert reference.allocated_amount == Decimal("100.0000")
        assert reference.payment_amount == Decimal("90.0000")
        assert reference.discount_amount == Decimal("10.0000")
        assert reference.difference_amount == Decimal("10.0000")
        assert reference.base_allocated_amount == Decimal("100.0000")
        assert reference.base_payment_amount == Decimal("90.0000")
        assert reference.fx_difference_amount == Decimal("0.0000")
        assert reference.outstanding_amount == Decimal("50.0000")
        assert reference.outstanding_amount_after == Decimal("-50.0000")


def test_rechazo_de_sobreasignacion_preserva_snapshots_cambiarios(entorno_contable_aislado):
    """La aplicación rechazada conserva sus importes y diferencia cambiaria."""
    from cacao_accounting.document_flow.payment import validate_payment_references_for_posting

    app = entorno_contable_aislado.app
    with app.app_context():
        _advance_accounts()
        bank_account_id = _bank_account()
        supplier_id = str(database.session.execute(select(Party.id).filter_by(code="PRV001")).scalar_one())
        invoice = _invoice(PurchaseInvoice, "supplier_id", supplier_id, "PI-2392-FX", Decimal("50"))
        payment_id = _payment(
            bank_account_id,
            invoice,
            Decimal("100"),
            "PAY-2392-FX",
            payment_amount=Decimal("3500"),
            base_allocated_amount=Decimal("3600"),
            base_payment_amount=Decimal("3500"),
            fx_difference_amount=Decimal("100"),
            exchange_rate=Decimal("36"),
            payment_exchange_rate=Decimal("35"),
        )
        payment = database.session.get(PaymentEntry, payment_id)

        with pytest.raises(ValueError, match="excede el saldo pendiente"):
            validate_payment_references_for_posting(payment)

        reference = database.session.execute(select(PaymentReference).filter_by(payment_id=payment_id)).scalar_one()
        assert reference.allocated_amount == Decimal("100.0000")
        assert reference.payment_amount == Decimal("3500.0000")
        assert reference.base_allocated_amount == Decimal("3600.0000")
        assert reference.base_payment_amount == Decimal("3500.0000")
        assert reference.fx_difference_amount == Decimal("100.0000")
        assert reference.outstanding_amount == Decimal("50.0000")
        assert reference.outstanding_amount_after == Decimal("-50.0000")


def test_posting_obsoleto_con_descuento_se_rechaza_y_concilia(entorno_contable_aislado):
    """Un descuento no autoriza recortar un borrador ni postear su excedente."""
    app = entorno_contable_aislado.app
    with app.app_context():
        _advance_accounts()
        defaults = database.session.execute(select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
        defaults.purchase_discount_account_id = str(
            database.session.execute(select(Accounts.id).filter_by(entity="cacao", code="4101")).scalar_one()
        )
        bank_account_id = _bank_account()
        supplier_id = str(database.session.execute(select(Party.id).filter_by(code="PRV001")).scalar_one())
        invoice = _invoice(PurchaseInvoice, "supplier_id", supplier_id, "PI-2392-POST", Decimal("100"))
        ledger_ids = _seed_invoice_gl_and_books(invoice, supplier_id)
        first = _payment(bank_account_id, invoice, Decimal("50"), "PAY-2392-POST-1")
        _post(first)

        second = _payment(
            bank_account_id,
            invoice,
            Decimal("90"),
            "PAY-2392-POST-2",
            payment_amount=Decimal("90"),
            discount_amount=Decimal("10"),
            difference_amount=Decimal("10"),
            base_allocated_amount=Decimal("100"),
            base_payment_amount=Decimal("90"),
            fx_difference_amount=Decimal("0"),
            exchange_rate=Decimal("1"),
            payment_exchange_rate=Decimal("1"),
        )
        reference = database.session.execute(select(PaymentReference).filter_by(payment_id=second)).scalar_one()
        reference.allocated_amount = Decimal("100")
        reference.total_amount = Decimal("100")
        reference.outstanding_amount = Decimal("100")
        reference.outstanding_amount_after = Decimal("0")
        relation = database.session.execute(select(DocumentRelation).filter_by(target_id=second)).scalar_one()
        relation.amount = Decimal("100")
        database.session.commit()

        payment = database.session.get(PaymentEntry, second)
        admin_id = str(database.session.execute(select(User.id).filter_by(user="admin")).scalar_one())
        with audit_actor(admin_id, "Admin"), approved_execution(payment, admin_id):
            with pytest.raises(PostingError, match="excede el saldo pendiente"):
                submit_document(payment)
        database.session.expire_all()
        reference = database.session.execute(select(PaymentReference).filter_by(payment_id=second)).scalar_one()
        assert reference.allocated_amount == Decimal("100.0000")
        assert reference.payment_amount == Decimal("90.0000")
        assert reference.discount_amount == Decimal("10.0000")
        assert reference.outstanding_amount == Decimal("100.0000")
        assert reference.outstanding_amount_after == Decimal("0.0000")
        assert database.session.get(PaymentEntry, second).docstatus == 0
        assert ARAPLedgerEntry.document_balance("purchase_invoice", str(invoice.id)) == Decimal("50")
        assert ARAPLedgerEntry.document_balance("payment_entry", second) == Decimal("0")
        assert database.session.scalar(select(func.count(GLEntry.id)).where(GLEntry.voucher_id == second)) == 0
        reconcile_arap_to_gl(
            company="cacao",
            as_of_date=date(2026, 5, 20),
            party_type="supplier",
            party_id=supplier_id,
            ledger_ids=ledger_ids,
        )


def test_posting_obsoleto_con_diferencia_cambiaria_se_rechaza_y_concilia(entorno_contable_aislado):
    """Una aplicación obsoleta en moneda extranjera se rechaza sin crear GL."""
    app = entorno_contable_aislado.app
    with app.app_context():
        _advance_accounts()
        defaults = database.session.execute(select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
        gain_account_id = str(
            database.session.execute(select(Accounts.id).filter_by(entity="cacao", code="4101")).scalar_one()
        )
        defaults.exchange_gain_account_id = gain_account_id
        for rate_date, rate in ((FECHA, Decimal("36")), (date(2026, 5, 20), Decimal("35"))):
            exists = database.session.execute(
                select(ExchangeRate.id).filter_by(origin="USD", destination="NIO", date=rate_date)
            ).scalar_one_or_none()
            if exists is None:
                database.session.add(ExchangeRate(origin="USD", destination="NIO", rate=rate, date=rate_date))
        bank_account_id = _bank_account("USD")
        supplier_id = str(database.session.execute(select(Party.id).filter_by(code="PRV001")).scalar_one())
        invoice = _invoice(
            PurchaseInvoice,
            "supplier_id",
            supplier_id,
            "PI-2392-FX-POST",
            Decimal("100"),
            currency="USD",
            exchange_rate=Decimal("36"),
        )
        ledger_ids = _seed_invoice_gl_and_books(invoice, supplier_id)
        first = _payment(
            bank_account_id,
            invoice,
            Decimal("50"),
            "PAY-2392-FX-POST-1",
            currency="USD",
            payment_rate=Decimal("36"),
            payment_amount=Decimal("50"),
            base_allocated_amount=Decimal("1800"),
            base_payment_amount=Decimal("1800"),
            fx_difference_amount=Decimal("0"),
            exchange_rate=Decimal("36"),
            payment_exchange_rate=Decimal("1"),
        )
        _post(first)
        reconcile_arap_to_gl(
            company="cacao",
            as_of_date=date(2026, 5, 20),
            party_type="supplier",
            party_id=supplier_id,
            ledger_ids=ledger_ids,
        )

        second = _payment(
            bank_account_id,
            invoice,
            Decimal("100"),
            "PAY-2392-FX-POST-2",
            currency="USD",
            payment_rate=Decimal("35"),
            payment_amount=Decimal("100"),
            base_allocated_amount=Decimal("3600"),
            base_payment_amount=Decimal("3500"),
            fx_difference_amount=Decimal("100"),
            exchange_rate=Decimal("36"),
            payment_exchange_rate=Decimal("1"),
        )
        reference = database.session.execute(select(PaymentReference).filter_by(payment_id=second)).scalar_one()
        reference.allocated_amount = Decimal("100")
        reference.outstanding_amount = Decimal("100")
        reference.outstanding_amount_after = Decimal("0")
        relation = database.session.execute(select(DocumentRelation).filter_by(target_id=second)).scalar_one()
        relation.amount = Decimal("100")
        database.session.commit()

        payment = database.session.get(PaymentEntry, second)
        admin_id = str(database.session.execute(select(User.id).filter_by(user="admin")).scalar_one())
        with audit_actor(admin_id, "Admin"), approved_execution(payment, admin_id):
            with pytest.raises(PostingError, match="excede el saldo pendiente"):
                submit_document(payment)
        database.session.expire_all()
        reference = database.session.execute(select(PaymentReference).filter_by(payment_id=second)).scalar_one()
        assert reference.allocated_amount == Decimal("100.0000")
        assert reference.payment_amount == Decimal("100.0000")
        assert reference.base_allocated_amount == Decimal("3600.0000")
        assert reference.base_payment_amount == Decimal("3500.0000")
        assert reference.fx_difference_amount == Decimal("100.0000")
        assert reference.outstanding_amount == Decimal("100.0000")
        assert reference.outstanding_amount_after == Decimal("0.0000")
        assert database.session.get(PaymentEntry, second).docstatus == 0
        assert ARAPLedgerEntry.document_balance("purchase_invoice", str(invoice.id)) == Decimal("50")
        assert ARAPLedgerEntry.document_balance("payment_entry", second) == Decimal("0")
        assert database.session.scalar(select(func.count(GLEntry.id)).where(GLEntry.voucher_id == second)) == 0
        reconcile_arap_to_gl(
            company="cacao",
            as_of_date=date(2026, 5, 20),
            party_type="supplier",
            party_id=supplier_id,
            ledger_ids=ledger_ids,
        )


def test_conciliacion_arap_gl_tras_rechazar_el_segundo_pago(entorno_contable_aislado):
    """El rechazo del segundo borrador conserva la conciliación del primero."""
    app = entorno_contable_aislado.app
    with app.app_context():
        _advance_accounts()
        bank_account_id = _bank_account()
        supplier_id = str(database.session.execute(select(Party.id).filter_by(code="PRV001")).scalar_one())
        invoice = _invoice(PurchaseInvoice, "supplier_id", supplier_id, "PI-1140-GL", Decimal("100"))
        ledger_ids = _seed_invoice_gl_and_books(invoice, supplier_id)
        first = _payment(bank_account_id, invoice, Decimal("100"), "PAY-1140-GL-1")
        second = _payment(bank_account_id, invoice, Decimal("100"), "PAY-1140-GL-2")
        database.session.commit()
        admin_id = str(database.session.execute(select(User.id).filter_by(user="admin")).scalar_one())

        payment = database.session.get(PaymentEntry, first)
        with audit_actor(admin_id, "Admin"), approved_execution(payment, admin_id):
            submit_document(payment)
        database.session.commit()
        payment = database.session.get(PaymentEntry, second)
        with audit_actor(admin_id, "Admin"), approved_execution(payment, admin_id):
            with pytest.raises(PostingError, match="excede el saldo pendiente"):
                submit_document(payment)

        assert ARAPLedgerEntry.document_balance("purchase_invoice", str(invoice.id)) == Decimal("0")
        assert ARAPLedgerEntry.document_balance("payment_entry", second) == Decimal("0")
        assert database.session.get(PaymentEntry, second).docstatus == 0
        reconcile_arap_to_gl(
            company="cacao",
            as_of_date=date(2026, 5, 20),
            party_type="supplier",
            party_id=supplier_id,
            ledger_ids=ledger_ids,
        )


def test_pago_con_residuo_de_tasa_subcentavo_purga_lineas_gl_en_cero(entorno_contable_aislado):
    """Un residuo de división menor al centavo no bloquea el posting del pago.

    El tipo de cambio de liquidación se deriva de saldo abierto / total del
    documento. Con una división inexacta el residuo de diferencia cambiaria y
    redondeo es subcentavo: ambas líneas se cuantizan a cero en la moneda del
    libro y deben purgarse, no rechazarse.
    """
    app = entorno_contable_aislado.app
    with app.app_context():
        _advance_accounts()
        defaults = database.session.execute(select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
        defaults.exchange_gain_account_id = str(
            database.session.execute(select(Accounts.id).filter_by(entity="cacao", code="4101")).scalar_one()
        )
        defaults.exchange_loss_account_id = str(
            database.session.execute(select(Accounts.id).filter_by(entity="cacao", code="5101")).scalar_one()
        )
        defaults.default_rounding_account_id = defaults.exchange_loss_account_id
        bank_account_id = _bank_account("USD")
        supplier_id = str(database.session.execute(select(Party.id).filter_by(code="PRV001")).scalar_one())
        invoice = _invoice(
            PurchaseInvoice,
            "supplier_id",
            supplier_id,
            "PI-SUBCENT",
            Decimal("11620.01"),
            currency="USD",
            exchange_rate=Decimal("0.027304624"),
        )
        invoice.outstanding_amount = Decimal("11620.01")
        invoice.base_outstanding_amount = Decimal("317.28")
        _seed_invoice_gl_and_books(invoice, supplier_id)
        payment_id = _payment(
            bank_account_id,
            invoice,
            Decimal("11620.01"),
            "PAY-SUBCENT",
            currency="USD",
            payment_rate=Decimal("0.027304624"),
        )

        _post(payment_id)

        database.session.expire_all()
        entries = database.session.execute(select(GLEntry).where(GLEntry.voucher_id == payment_id)).scalars().all()
        assert entries
        assert all(entry.debit or entry.credit for entry in entries)
        for ledger_id in {entry.ledger_id for entry in entries}:
            ledger_entries = [entry for entry in entries if entry.ledger_id == ledger_id]
            debit = sum((Decimal(entry.debit or 0) for entry in ledger_entries), Decimal("0"))
            credit = sum((Decimal(entry.credit or 0) for entry in ledger_entries), Decimal("0"))
            assert debit == credit
        assert database.session.get(PaymentEntry, payment_id).docstatus == 1
