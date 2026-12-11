# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1161: la revaluación incluye el GL de las notas relacionadas.

Una factura reducida por una nota de crédito debe comparar el mismo conjunto
de transacciones en su saldo abierto y en su valor contable anterior.
"""

# pylint: disable=duplicate-code,too-many-arguments,too-many-positional-arguments

from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy import select

from cacao_accounting.accounting_engine.document_builders import _document_carrying_value_in_ledger
from cacao_accounting.contabilidad.exchange_revaluation_service import ExchangeRevaluationService
from cacao_accounting.database import (
    Accounts,
    Book,
    CompanyDefaultAccount,
    DocumentRelation,
    ExchangeRate,
    GLEntry,
    Party,
    PurchaseInvoice,
    SalesInvoice,
    database,
)

FECHA = date(2026, 5, 15)
CIERRE = date(2026, 5, 31)


def _customer_id() -> str:
    """Devuelve el cliente del escenario contable."""
    return str(database.session.execute(select(Party.id).filter_by(code="CLI001")).scalar_one())


def _receivable_id() -> str:
    """Cuenta de cartera del escenario."""
    return str(database.session.execute(select(Accounts.id).filter_by(entity="cacao", code="1105")).scalar_one())


def _invoice(party_id: str, document_type: str, number: str, total: Decimal, is_return: bool = False) -> SalesInvoice:
    """Crea una factura o nota de venta publicada en USD."""
    invoice = SalesInvoice(
        company="cacao",
        customer_id=party_id,
        document_type=document_type,
        document_no=number,
        posting_date=FECHA,
        docstatus=1,
        is_return=is_return,
        total=total,
        grand_total=total,
        base_total=total * Decimal("36"),
        base_grand_total=total * Decimal("36"),
        transaction_currency="USD",
        base_currency="NIO",
        exchange_rate=Decimal("36"),
    )
    database.session.add(invoice)
    database.session.flush()
    return invoice


def _gl(
    book: Book,
    party_id: str,
    account_id: str,
    document: SalesInvoice | PurchaseInvoice,
    debit: Decimal,
    credit: Decimal,
    party_type: str | None = "customer",
    is_cancelled: bool = False,
    modified: datetime | None = None,
) -> None:
    """Registra una línea GL del documento en el libro indicado."""
    entry = GLEntry(
        company="cacao",
        ledger_id=book.id,
        account_id=account_id,
        debit=debit,
        credit=credit,
        debit_in_account_currency=debit / Decimal("36") if debit > 0 else Decimal("0"),
        credit_in_account_currency=credit / Decimal("36") if credit > 0 else Decimal("0"),
        account_currency="USD",
        company_currency="NIO",
        exchange_rate=Decimal("36"),
        party_type=party_type,
        party_id=party_id if party_type else None,
        posting_date=FECHA,
        voucher_type=str(document.document_type),
        voucher_id=str(document.id),
        document_no=document.document_no,
    )
    if is_cancelled:
        entry.is_cancelled = True
    if modified is not None:
        entry.modified = modified
    database.session.add(entry)


def _scenario(
    note_cancelled_at: datetime | None = None,
    relation_created: datetime = datetime(2026, 5, 20, tzinfo=timezone.utc),
) -> tuple[str, str, list[str]]:
    """Crea factura de 100, nota de crédito de 25 y su evidencia GL."""
    party_id = _customer_id()
    receivable_id = _receivable_id()
    books = database.session.execute(select(Book).where(Book.entity == "cacao", Book.status == "activo")).scalars().all()
    invoice = _invoice(party_id, "sales_invoice", "FAC-1161", Decimal("100"))
    note = _invoice(party_id, "sales_credit_note", "NC-1161", Decimal("25"), is_return=True)
    income_id = str(database.session.execute(select(Accounts.id).filter_by(entity="cacao", code="4101")).scalar_one())
    for book in books:
        _gl(book, party_id, receivable_id, invoice, Decimal("3600"), Decimal("0"))
        _gl(book, party_id, income_id, invoice, Decimal("0"), Decimal("3600"), party_type=None)
        _gl(
            book,
            party_id,
            receivable_id,
            note,
            Decimal("0"),
            Decimal("900"),
            is_cancelled=note_cancelled_at is not None,
            modified=note_cancelled_at,
        )
        _gl(book, party_id, income_id, note, Decimal("900"), Decimal("0"), party_type=None)
    database.session.add(
        DocumentRelation(
            source_type="sales_invoice",
            source_id=str(invoice.id),
            target_type="sales_credit_note",
            target_id=str(note.id),
            company="cacao",
            amount=Decimal("25"),
            qty=Decimal("25"),
            relation_type="invoice_reversal",
            status="reverted" if note_cancelled_at is not None else "active",
            reversed_at=note_cancelled_at,
            created=relation_created,
        )
    )
    database.session.add(ExchangeRate(origin="USD", destination="NIO", rate=Decimal("36"), date=CIERRE))
    defaults = database.session.execute(select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
    defaults.unrealized_exchange_gain_account_id = str(
        database.session.execute(select(Accounts.id).filter_by(entity="cacao", code="4101")).scalar_one()
    )
    defaults.unrealized_exchange_loss_account_id = str(
        database.session.execute(select(Accounts.id).filter_by(entity="cacao", code="5101")).scalar_one()
    )
    database.session.commit()
    return str(invoice.id), receivable_id, [str(book.id) for book in books]


def test_valor_contable_incluye_el_gl_de_la_nota(entorno_contable_aislado):
    """La factura de 3,600 menos la nota de 900 expone 2,700 en libros."""
    app = entorno_contable_aislado.app
    with app.app_context():
        invoice_id, receivable_id, ledger_ids = _scenario()
        for ledger_id in ledger_ids:
            carrying = _document_carrying_value_in_ledger(
                company="cacao",
                document_type="sales_invoice",
                document_id=invoice_id,
                exclude_payment_id="",
                party_account_id=receivable_id,
                ledger_id=ledger_id,
                receivable=True,
                as_of_date=CIERRE,
            )
            assert carrying == Decimal("2700.0000")


def test_revaluacion_sin_cambio_de_tasa_no_ajusta_la_factura_con_nota(entorno_contable_aislado):
    """Con la tasa de cierre igual a la histórica no hay diferencia ficticia."""
    app = entorno_contable_aislado.app
    with app.app_context():
        _scenario()

        run = ExchangeRevaluationService().run(company="cacao", period_id="P2026-05")

        assert run.affected_documents_count == 0
        items = database.session.execute(select(GLEntry).where(GLEntry.voucher_type == "exchange_revaluation")).scalars().all()
        assert items == []


def _purchase_scenario(
    note_cancelled_at: datetime | None = None,
    relation_created: datetime = datetime(2026, 5, 20, tzinfo=timezone.utc),
) -> tuple[str, str, list[str], str]:
    """Crea factura de compra de 100, nota de crédito de 25 y su evidencia GL."""
    supplier = database.session.execute(select(Party).filter_by(code="PRV001")).scalar_one()
    party_id = str(supplier.id)
    supplier_name = str(supplier.name)
    payable_id = str(database.session.execute(select(Accounts.id).filter_by(entity="cacao", code="2101")).scalar_one())
    expense_id = str(database.session.execute(select(Accounts.id).filter_by(entity="cacao", code="5201")).scalar_one())
    books = database.session.execute(select(Book).where(Book.entity == "cacao", Book.status == "activo")).scalars().all()
    common = {
        "company": "cacao",
        "supplier_id": party_id,
        "supplier_name": supplier_name,
        "posting_date": FECHA,
        "docstatus": 1,
        "total": Decimal("100"),
        "grand_total": Decimal("100"),
        "base_total": Decimal("3600"),
        "base_grand_total": Decimal("3600"),
        "transaction_currency": "USD",
        "base_currency": "NIO",
        "exchange_rate": Decimal("36"),
    }
    invoice = PurchaseInvoice(document_type="purchase_invoice", document_no="FAC-C-2391", **common)
    note = PurchaseInvoice(
        document_type="purchase_credit_note",
        document_no="NC-C-2391",
        is_return=True,
        **common,
    )
    database.session.add_all([invoice, note])
    database.session.flush()
    for book in books:
        _gl(book, party_id, payable_id, invoice, Decimal("0"), Decimal("3600"), party_type="supplier")
        _gl(book, party_id, expense_id, invoice, Decimal("3600"), Decimal("0"), party_type=None)
        _gl(
            book,
            party_id,
            payable_id,
            note,
            Decimal("900"),
            Decimal("0"),
            party_type="supplier",
            is_cancelled=note_cancelled_at is not None,
            modified=note_cancelled_at,
        )
        _gl(book, party_id, expense_id, note, Decimal("0"), Decimal("900"), party_type=None)
    database.session.add(
        DocumentRelation(
            source_type="purchase_invoice",
            source_id=str(invoice.id),
            target_type="purchase_credit_note",
            target_id=str(note.id),
            company="cacao",
            amount=Decimal("25"),
            qty=Decimal("25"),
            relation_type="invoice_reversal",
            status="reverted" if note_cancelled_at is not None else "active",
            reversed_at=note_cancelled_at,
            created=relation_created,
        )
    )
    database.session.commit()
    return str(invoice.id), payable_id, [str(book.id) for book in books], str(note.id)


def test_nota_de_venta_cancelada_despues_del_corte_conserva_el_valor(entorno_contable_aislado):
    """La nota vigente al corte sigue restando aunque se anule después."""
    app = entorno_contable_aislado.app
    with app.app_context():
        invoice_id, receivable_id, ledger_ids = _scenario(datetime(2026, 6, 10, tzinfo=timezone.utc))

        for ledger_id in ledger_ids:
            carrying = _document_carrying_value_in_ledger(
                company="cacao",
                document_type="sales_invoice",
                document_id=invoice_id,
                exclude_payment_id="",
                party_account_id=receivable_id,
                ledger_id=ledger_id,
                receivable=True,
                as_of_date=CIERRE,
            )
            assert carrying == Decimal("2700.0000")

        run = ExchangeRevaluationService().run(company="cacao", period_id="P2026-05")

        assert run.affected_documents_count == 0
        items = database.session.execute(select(GLEntry).where(GLEntry.voucher_type == "exchange_revaluation")).scalars().all()
        assert items == []


def test_nota_de_venta_cancelada_antes_del_corte_se_excluye(entorno_contable_aislado):
    """Una nota anulada antes del corte no forma parte del valor histórico."""
    app = entorno_contable_aislado.app
    with app.app_context():
        invoice_id, receivable_id, ledger_ids = _scenario(datetime(2026, 5, 10, tzinfo=timezone.utc))

        for ledger_id in ledger_ids:
            carrying = _document_carrying_value_in_ledger(
                company="cacao",
                document_type="sales_invoice",
                document_id=invoice_id,
                exclude_payment_id="",
                party_account_id=receivable_id,
                ledger_id=ledger_id,
                receivable=True,
                as_of_date=CIERRE,
            )
            assert carrying == Decimal("3600.0000")


def test_nota_de_compra_cancelada_despues_del_corte_conserva_el_valor(entorno_contable_aislado):
    """La nota de compra vigente al corte también se reconstruye en el pasivo."""
    app = entorno_contable_aislado.app
    with app.app_context():
        invoice_id, payable_id, ledger_ids, _note_id_value = _purchase_scenario(datetime(2026, 6, 10, tzinfo=timezone.utc))

        for ledger_id in ledger_ids:
            carrying = _document_carrying_value_in_ledger(
                company="cacao",
                document_type="purchase_invoice",
                document_id=invoice_id,
                exclude_payment_id="",
                party_account_id=payable_id,
                ledger_id=ledger_id,
                receivable=False,
                as_of_date=CIERRE,
            )
            assert carrying == Decimal("2700.0000")


def test_nota_aplicada_despues_del_corte_se_excluye(entorno_contable_aislado):
    """Una relación activa creada después del corte no altera el valor histórico."""
    app = entorno_contable_aislado.app
    with app.app_context():
        invoice_id, receivable_id, ledger_ids = _scenario(relation_created=datetime(2026, 6, 10, tzinfo=timezone.utc))

        for ledger_id in ledger_ids:
            carrying = _document_carrying_value_in_ledger(
                company="cacao",
                document_type="sales_invoice",
                document_id=invoice_id,
                exclude_payment_id="",
                party_account_id=receivable_id,
                ledger_id=ledger_id,
                receivable=True,
                as_of_date=CIERRE,
            )
            assert carrying == Decimal("3600.0000")
