# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Ledger documental de cuentas por cobrar y pagar.

El módulo mantiene el saldo de cada documento en su moneda documental y una
valoración independiente por libro.  Los movimientos se crean únicamente al
contabilizar o anular una operación; los cachés de los documentos siguen siendo
una optimización para consultas del día actual.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_EVEN, Decimal
from types import SimpleNamespace
from typing import Any, Iterable, cast

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm.attributes import set_committed_value

from cacao_accounting.currency_precision import CurrencyPrecisionError, currency_decimals
from cacao_accounting.numbers import money_quantum, quantize_exchange_rate
from cacao_accounting.database import (
    ARAPLedgerBookEntry,
    ARAPLedgerEntry,
    ARAPOpenItem,
    Accounts,
    Book,
    ComprobanteContable,
    ComprobanteContableDetalle,
    Entity,
    ExchangeRate,
    GLEntry,
    PaymentEntry,
    PaymentReference,
    PurchaseInvoice,
    PurchaseOrder,
    SalesInvoice,
    SalesOrder,
    database,
)
from cacao_accounting.document_flow.registry import DOCUMENT_TYPES, normalize_doctype, payment_reference_affects_arap


from cacao_accounting.i18n import _


def _decimal(value: Any) -> Decimal:
    """Normaliza valores ORM y evita cálculos con ``None``."""
    return Decimal(str(value or "0"))


def _positive_finite_rate(value: Any) -> Decimal | None:
    """Return a positive finite rate or ``None`` for unusable stored values."""
    rate = _decimal(value)
    return rate if rate.is_finite() and rate > 0 else None


def _book_quantum(currency: str) -> Decimal:
    """Resolve the book's configured monetary unit for final valuation."""
    try:
        return money_quantum(currency_decimals(currency))
    except CurrencyPrecisionError as exc:
        raise ValueError(f"Book currency {currency} has no configured precision") from exc


def _document_type(document: Any) -> str:
    """Obtiene el tipo estable usado por el registro documental."""
    return str(getattr(document, "document_type", None) or getattr(document, "__tablename__", ""))


def _is_return_document(document: Any) -> bool:
    """Identifica devoluciones/notas de credito con el mismo criterio del GL.

    El motor contable revierte una nota de credito cuando ``is_return`` es
    verdadero o cuando el ``document_type`` es ``sales_credit_note`` /
    ``purchase_credit_note``. El subledger debe usar el mismo criterio para no
    divergir de las lineas de la cuenta de control.
    """
    if bool(getattr(document, "is_return", False)) or bool(getattr(document, "is_reversal", False)):
        return True
    return _document_type(document).lower() in {"sales_credit_note", "purchase_credit_note"}


def _ledger_type(document: Any) -> str:
    """Resuelve AR para ventas y AP para compras."""
    if isinstance(document, PaymentEntry):
        return "AR" if getattr(document, "party_type", None) == "customer" else "AP"
    return "AR" if isinstance(document, SalesInvoice) or _document_type(document).startswith("sales_") else "AP"


def _payment_party_sign(document: PaymentEntry) -> Decimal:
    """Signo del movimiento del pago sobre el saldo documental del tercero.

    Un cobro de cliente y un pago a proveedor LIQUIDAN el saldo del tercero (lo
    reducen): signo -1. Un reembolso (pago a cliente / cobro de proveedor, por
    ejemplo contra una nota de credito) AUMENTA el saldo documental: signo +1.
    Asi el subledger sigue el mismo sentido que las lineas GL de la cuenta de
    control del tercero.
    """
    receive = getattr(document, "payment_type", "") == "receive"
    if _ledger_type(document) == "AR":
        return Decimal("-1") if receive else Decimal("1")
    return Decimal("1") if receive else Decimal("-1")


def _party_id(document: Any) -> str | None:
    """Obtiene el tercero dueño del saldo documental."""
    return (
        getattr(document, "customer_id", None) or getattr(document, "supplier_id", None) or getattr(document, "party_id", None)
    )


def _document_amount(document: Any) -> Decimal:
    """Obtiene el importe nominal de apertura de un documento."""
    return _decimal(
        getattr(document, "grand_total", None)
        or getattr(document, "paid_amount", None)
        or getattr(document, "received_amount", None)
    )


def _currency(document: Any) -> str | None:
    """Obtiene la moneda documental explícita."""
    return getattr(document, "transaction_currency", None) or getattr(document, "currency", None)


def _party_gl_entries(entries: Iterable[GLEntry], party_id: str | None) -> list[GLEntry]:
    """Filtra las líneas GL que representan el saldo del tercero."""
    if not party_id:
        return []
    return [entry for entry in entries if str(getattr(entry, "party_id", None) or "") == str(party_id)]


def _book_value_from_gl(entry: GLEntry, ledger_type: str) -> Decimal:
    """Convierte una línea GL al signo normal del subledger."""
    net = _decimal(entry.debit) - _decimal(entry.credit)
    return net if ledger_type == "AR" else -net


def _book_entries_for(ledger_id: str | None, entries: Iterable[GLEntry]) -> list[GLEntry]:
    """Selecciona las líneas GL de un libro."""
    return [entry for entry in entries if str(getattr(entry, "ledger_id", None) or "") == str(ledger_id or "")]


def _book_entry_account(
    gl_entry: GLEntry | None,
    account_id: str | None,
    account_code: str | None,
) -> tuple[str | None, str | None]:
    """Resuelve la cuenta contable y su código para una valoración por libro."""
    resolved_account_id = str(account_id or getattr(gl_entry, "account_id", None) or "") or None
    resolved_account_code = str(account_code or getattr(gl_entry, "account_code", None) or "") or None
    if resolved_account_id and not resolved_account_code:
        account = database.session.get(Accounts, resolved_account_id)
        if account is not None:
            resolved_account_code = str(account.code or "") or None
    return resolved_account_id, resolved_account_code


def _add_book_entry(
    movement: ARAPLedgerEntry,
    *,
    book: Book,
    amount: Decimal,
    gl_entry: GLEntry | None,
    is_reversal: bool = False,
    reversal_of: ARAPLedgerBookEntry | None = None,
    account_id: str | None = None,
    account_code: str | None = None,
) -> None:
    """Agrega una valoración por libro con débito/crédito normalizado."""
    if not amount:
        return
    document_amount = _decimal(movement.document_amount)
    exchange_rate = quantize_exchange_rate(abs(amount / document_amount)) if document_amount else Decimal("1")
    # book_amount/debit/credit son importes monetarios del libro: se ajustan a
    # la precisión de la moneda del libro antes de persistirse.
    book_amount = amount.quantize(_book_quantum(str(book.currency)), rounding=ROUND_HALF_EVEN)
    if movement.ledger_type == "AR":
        debit = book_amount if book_amount > 0 else Decimal("0")
        credit = -book_amount if book_amount < 0 else Decimal("0")
    else:
        debit = -book_amount if book_amount < 0 else Decimal("0")
        credit = book_amount if book_amount > 0 else Decimal("0")
    resolved_account_id, resolved_account_code = _book_entry_account(gl_entry, account_id, account_code)
    row = ARAPLedgerBookEntry(
        ledger_entry_id=movement.id,
        ledger_id=book.id,
        posting_date=movement.posting_date,
        document_currency=movement.currency,
        book_currency=book.currency,
        document_amount=document_amount,
        book_amount=book_amount,
        exchange_rate=exchange_rate,
        debit=debit,
        credit=credit,
        gl_entry_id=getattr(gl_entry, "id", None),
        account_id=resolved_account_id,
        account_code=resolved_account_code,
        is_reversal=is_reversal,
        reversal_of=getattr(reversal_of, "id", None),
    )
    database.session.add(row)


def _add_synthetic_opening_books(
    movement: ARAPLedgerEntry,
    party_id: str | None,
    fallback_rate: Decimal,
    *,
    account_id: str | None = None,
) -> None:
    """Valora una apertura sintética en cada libro activo de la compañía.

    ``fallback_rate`` es la tasa histórica del documento o del pago que origina
    la apertura. Se usa solo cuando no hay líneas GL ni tasas registradas hacia
    el libro de la moneda funcional; pasar una tasa fija de 1 valoraría erróneamente
    1:1 una operación en moneda extranjera (#2118).
    """
    entries = (
        database.session.execute(
            select(GLEntry).where(
                GLEntry.company == movement.company,
                GLEntry.voucher_type == movement.voucher_type,
                GLEntry.voucher_id == movement.voucher_id,
                GLEntry.is_cancelled.is_(False),
            )
        )
        .scalars()
        .all()
    )
    party_entries = _party_gl_entries(entries, party_id)
    document_amount = _decimal(movement.document_amount)
    for book in _active_books(movement.company):
        candidates = _book_entries_for(str(book.id), party_entries)
        if candidates:
            amount = sum((_book_value_from_gl(row, movement.ledger_type) for row in candidates), Decimal("0"))
            _add_book_entry(movement, book=book, amount=amount, gl_entry=candidates[0], account_id=account_id)
            continue
        rate = _book_exchange_rate(
            movement.company,
            movement.currency,
            str(book.currency or movement.currency),
            movement.posting_date,
            fallback_rate,
        )
        _add_book_entry(
            movement,
            book=book,
            amount=(document_amount * rate).quantize(_book_quantum(str(book.currency or movement.currency))),
            gl_entry=None,
            account_id=account_id,
        )


@dataclass(frozen=True)
class MovementOptions:
    """Metadatos opcionales de enrutamiento de un movimiento documental."""

    reference_type: str | None = None
    reference_id: str | None = None
    is_reversal: bool = False
    reversal_of: str | None = None
    ledger_type: str | None = None
    party_type: str | None = None
    party_id: str | None = None
    currency: str | None = None
    document_type: str | None = None
    document_id: str | None = None
    economic_line_id: str | None = None
    posting_date: date | None = None
    voucher_type: str | None = None
    voucher_id: str | None = None


def _new_movement(
    document: Any,
    *,
    amount: Decimal,
    event_type: str,
    options: MovementOptions | None = None,
) -> ARAPLedgerEntry:
    """Construye un movimiento documental."""
    opts = options or MovementOptions()
    movement = ARAPLedgerEntry(
        company=str(getattr(document, "company", None) or getattr(document, "entity", "")),
        ledger_type=opts.ledger_type or _ledger_type(document),
        party_type=str(
            opts.party_type
            or getattr(document, "party_type", None)
            or ("customer" if (opts.ledger_type or _ledger_type(document)) == "AR" else "supplier")
        ),
        party_id=str(opts.party_id or _party_id(document) or ""),
        document_type=opts.document_type or _document_type(document),
        document_id=str(opts.document_id or document.id),
        document_no=getattr(document, "document_no", None),
        posting_date=opts.posting_date
        or getattr(document, "posting_date", None)
        or getattr(document, "date", None)
        or date.today(),
        document_date=getattr(document, "posting_date", None) or getattr(document, "date", None),
        event_type=event_type,
        currency=str(opts.currency or _currency(document) or ""),
        document_amount=amount,
        economic_line_id=opts.economic_line_id,
        reference_type=opts.reference_type,
        reference_id=opts.reference_id,
        voucher_type=opts.voucher_type or _document_type(document),
        voucher_id=str(opts.voucher_id or document.id),
        is_reversal=opts.is_reversal,
        reversal_of=opts.reversal_of,
    )
    database.session.add(movement)
    database.session.flush()
    return movement


def _active_books(company: str) -> list[Book]:
    """Obtiene todos los libros activos de una compañía."""
    return list(database.session.execute(select(Book).where(Book.entity == company, Book.status == "activo")).scalars().all())


def _upsert_open_item_cache(
    *,
    movement: ARAPLedgerEntry,
    amount: Decimal,
    direction: str,
    account_id: str,
    economic_line_id: str,
    unallocated_amount: Decimal | None = None,
) -> ARAPOpenItem:
    """Mantiene el saldo rápido de un movimiento documental.

    La fila no sustituye a ``ARAPLedgerEntry``: únicamente materializa el
    saldo positivo actual para búsquedas y selectores. Las anulaciones y
    aplicaciones siguen registrándose como movimientos append-only.
    """
    row = database.session.execute(
        select(ARAPOpenItem).where(
            ARAPOpenItem.document_type == movement.document_type,
            ARAPOpenItem.document_id == movement.document_id,
            ARAPOpenItem.economic_line_id == economic_line_id,
        )
    ).scalar_one_or_none()
    value = abs(_decimal(unallocated_amount if unallocated_amount is not None else amount))
    if row is None:
        row = ARAPOpenItem(
            company=movement.company,
            ledger_type=movement.ledger_type,
            party_type=movement.party_type,
            party_id=movement.party_id,
            account_id=account_id,
            document_type=movement.document_type,
            document_id=movement.document_id,
            document_no=movement.document_no,
            economic_line_id=economic_line_id,
            posting_date=movement.posting_date,
            document_date=movement.document_date,
            currency=movement.currency,
            original_amount=abs(_decimal(amount)),
            unallocated_amount=value,
            direction=direction,
            status="open" if value else "closed",
            source_voucher_type=movement.voucher_type,
            source_voucher_id=movement.voucher_id,
        )
        database.session.add(row)
    else:
        row.unallocated_amount = value
        row.status = "open" if value else "closed"
        row.version = int(row.version or 1) + 1
    database.session.flush()
    return row


def _reserve_sqlite_open_item_writer() -> None:
    """Reserve SQLite's writer before reading shared open-item balances."""
    if database.engine.dialect.name != "sqlite":
        return
    connection = database.session.connection()
    raw_connection = connection.connection.driver_connection
    if raw_connection is not None and not raw_connection.in_transaction:
        connection.exec_driver_sql("BEGIN IMMEDIATE")


def _lock_open_item_caches(*items: ARAPOpenItem | None) -> dict[str, ARAPOpenItem]:
    """Lock and refresh open-item caches in deterministic ID order."""
    _reserve_sqlite_open_item_writer()
    item_ids = sorted({str(item.id) for item in items if item is not None and item.id})
    locked: dict[str, ARAPOpenItem] = {}
    for item_id in item_ids:
        row = database.session.execute(
            select(ARAPOpenItem).where(ARAPOpenItem.id == item_id).with_for_update().execution_options(populate_existing=True)
        ).scalar_one_or_none()
        if row is not None:
            locked[item_id] = row
    return locked


def _lock_open_item_caches_for_movements(movements: Iterable[ARAPLedgerEntry]) -> list[ARAPOpenItem]:
    """Lock cache rows for movements in ID order using a current database read."""
    cache_keys = {
        (movement.document_type, movement.document_id, movement.economic_line_id or movement.document_id)
        for movement in movements
    }
    if not cache_keys:
        return []
    _reserve_sqlite_open_item_writer()
    conditions = [
        and_(
            ARAPOpenItem.document_type == document_type,
            ARAPOpenItem.document_id == document_id,
            ARAPOpenItem.economic_line_id == economic_line_id,
        )
        for document_type, document_id, economic_line_id in cache_keys
    ]
    return list(
        database.session.execute(
            select(ARAPOpenItem)
            .where(or_(*conditions))
            .order_by(ARAPOpenItem.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        .scalars()
        .all()
    )


def _consume_open_item_cache(row: ARAPOpenItem, amount: Decimal) -> None:
    """Consume saldo sobre un open item ya bloqueado por la transacción."""
    consumed = abs(_decimal(amount))
    available = _decimal(row.unallocated_amount)
    if consumed > available:
        raise ValueError(_("La aplicación excede el saldo pendiente del documento."))
    remaining = available - consumed
    row.unallocated_amount = remaining
    row.status = "open" if remaining else "closed"
    row.version = int(row.version or 1) + 1
    database.session.add(row)


def _decrease_open_item_cache(open_item_id: str | None, amount: Decimal) -> None:
    """Consume una parte de un open item cacheado, sin alterar su historia."""
    if not open_item_id:
        return
    row = _lock_open_item_caches(database.session.get(ARAPOpenItem, open_item_id)).get(open_item_id)
    if row is not None:
        _consume_open_item_cache(row, amount)


def _movement_book_exchange_rate(movement: ARAPLedgerEntry, book: Book) -> Decimal | None:
    """Return the exchange-rate snapshot already recorded for a movement and book."""
    rate = database.session.execute(
        select(ARAPLedgerBookEntry.exchange_rate).where(
            ARAPLedgerBookEntry.ledger_entry_id == movement.id,
            ARAPLedgerBookEntry.ledger_id == book.id,
        )
    ).scalar_one_or_none()
    return _positive_finite_rate(rate) if rate is not None else None


def _open_item_book_exchange_rate(open_item: ARAPOpenItem, book: Book) -> Decimal | None:
    """Return the original opening rate for an open item in a specific book."""
    rate = database.session.execute(
        select(ARAPLedgerBookEntry.exchange_rate)
        .join(ARAPLedgerEntry, ARAPLedgerBookEntry.ledger_entry_id == ARAPLedgerEntry.id)
        .where(
            ARAPLedgerEntry.document_type == open_item.document_type,
            ARAPLedgerEntry.document_id == open_item.document_id,
            ARAPLedgerEntry.economic_line_id == open_item.economic_line_id,
            ARAPLedgerEntry.event_type == "opening",
            ARAPLedgerEntry.is_reversal.is_(False),
            ARAPLedgerBookEntry.ledger_id == book.id,
        )
        .order_by(ARAPLedgerEntry.posting_date, ARAPLedgerEntry.id)
        .limit(1)
    ).scalar_one_or_none()
    return _positive_finite_rate(rate) if rate is not None else None


def _close_open_item_cache_for_movement(movement: ARAPLedgerEntry) -> None:
    """Cierra el snapshot rápido cuando una reversa ya neutraliza su origen."""
    economic_line_id = movement.economic_line_id or movement.document_id
    row = database.session.execute(
        select(ARAPOpenItem).where(
            ARAPOpenItem.document_type == movement.document_type,
            ARAPOpenItem.document_id == movement.document_id,
            ARAPOpenItem.economic_line_id == economic_line_id,
        )
    ).scalar_one_or_none()
    if row is None:
        return
    row = _lock_open_item_caches(row).get(str(row.id))
    if row is None:
        return
    row.unallocated_amount = Decimal("0")
    row.status = "closed"
    row.version = int(row.version or 1) + 1
    database.session.add(row)


def _book_exchange_rate(company: str, source: str, target: str, posting_date: date, fallback: Decimal) -> Decimal:
    """Obtiene una tasa snapshot entre la moneda documental y la del libro."""
    if source == target:
        return Decimal("1")
    row = database.session.execute(
        select(ExchangeRate)
        .where(ExchangeRate.origin == source, ExchangeRate.destination == target, ExchangeRate.date <= posting_date)
        .order_by(ExchangeRate.date.desc())
        .limit(1)
        .with_for_update()
    ).scalar_one_or_none()
    direct_rate = _positive_finite_rate(row.rate) if row else None
    if direct_rate is not None:
        return direct_rate
    inverse = database.session.execute(
        select(ExchangeRate)
        .where(ExchangeRate.origin == target, ExchangeRate.destination == source, ExchangeRate.date <= posting_date)
        .order_by(ExchangeRate.date.desc())
        .limit(1)
        .with_for_update()
    ).scalar_one_or_none()
    inverse_rate = _positive_finite_rate(inverse.rate) if inverse else None
    if inverse_rate is not None:
        # La tasa inversa se persiste en una columna de escala 9: se cuantiza
        # en esta frontera con el mismo contrato que el resolver de moneda.
        return quantize_exchange_rate(Decimal("1") / inverse_rate)
    company_currency = database.session.execute(select(Entity.currency).where(Entity.code == company)).scalar_one_or_none()
    fallback_rate = _positive_finite_rate(fallback)
    if target == company_currency and fallback_rate is not None:
        return fallback_rate
    from cacao_accounting.contabilidad.posting_service import PostingError

    raise PostingError(
        _("No existe tipo de cambio registrado para %(origin)s -> %(destination)s en la fecha %(posting_date)s.")
        % {"origin": source, "destination": target, "posting_date": posting_date}
    )


def post_document_ar_ap(document: Any, entries: Iterable[GLEntry]) -> list[ARAPLedgerEntry]:
    """Registra la apertura documental y la valoración GL de una factura.

    La apertura es idempotente: si el movimiento de apertura del documento ya
    existe no se duplica, lo que permite invocar la función desde
    ``post_document_to_gl`` y desde ``submit_document`` sin riesgo de
    registrar dos veces el mismo documento.
    """
    if not isinstance(document, (SalesInvoice, PurchaseInvoice)):
        return []
    if _party_id(document) is None or not _currency(document):
        return []
    existing = database.session.execute(
        select(ARAPLedgerEntry)
        .where(
            ARAPLedgerEntry.document_type == _document_type(document),
            ARAPLedgerEntry.document_id == str(document.id),
            ARAPLedgerEntry.event_type == "opening",
            ARAPLedgerEntry.is_reversal.is_(False),
        )
        .order_by(ARAPLedgerEntry.id)
        .limit(1)
    ).scalar_one_or_none()
    if existing is not None:
        return [existing]
    # Devoluciones/credit notes reduce the documentary balance and therefore
    # enter the subledger with the opposite sign of a normal invoice.
    sign = Decimal("-1") if _is_return_document(document) else Decimal("1")
    movement = _new_movement(document, amount=sign * _document_amount(document), event_type="opening")
    party_entries = _party_gl_entries(entries, _party_id(document))
    account_id = str(getattr(party_entries[0], "account_id", None) or "") if party_entries else ""
    if account_id:
        _upsert_open_item_cache(
            movement=movement,
            amount=abs(sign * _document_amount(document)),
            direction="debit" if sign * _document_amount(document) > 0 else "credit",
            account_id=account_id,
            economic_line_id=str(document.id),
        )
    books = _active_books(str(document.company))
    for book in books:
        candidates = _book_entries_for(str(book.id), party_entries)
        if not candidates:
            continue
        _add_book_entry(
            movement,
            book=book,
            amount=sum((_book_value_from_gl(row, movement.ledger_type) for row in candidates), Decimal("0")),
            gl_entry=candidates[0],
        )
    return [movement]


def _refresh_reversal_document_caches(document: Any) -> None:
    """Refresh a credit/debit note and its invoice after its state changes."""
    document_type = _document_type(document)
    if document_type not in {
        "sales_credit_note",
        "sales_debit_note",
        "sales_return",
        "purchase_credit_note",
        "purchase_debit_note",
    }:
        return

    from cacao_accounting.document_flow.payment import refresh_outstanding_amount_cache

    refresh_outstanding_amount_cache(document)
    source_id = getattr(document, "reversal_of", None)
    if not source_id:
        return
    source_model = SalesInvoice if document_type.startswith("sales_") else PurchaseInvoice
    source = database.session.get(source_model, str(source_id))
    if source is not None and str(source.company) == str(document.company):
        refresh_outstanding_amount_cache(source)


def _populate_existing_payment_opening_books(
    existing_opening: ARAPLedgerEntry,
    document: PaymentEntry,
    entries: Iterable[GLEntry],
    total: Decimal,
    payment_sign: Decimal,
) -> None:
    """Popula las valoraciones por libro si la apertura ya existe pero no tenia valoraciones."""
    if not existing_opening.book_entries and total:
        party_entries = _party_gl_entries(entries, _party_id(document))
        payment_account_id = str(getattr(party_entries[0], "account_id", None) or "") if party_entries else None
        payment_currency = str(_currency(document) or "")
        payment_date = getattr(document, "posting_date", None) or date.today()
        for book in _active_books(str(document.company)):
            rate = _book_exchange_rate(
                str(document.company),
                payment_currency,
                str(book.currency or payment_currency),
                payment_date,
                _decimal(document.exchange_rate),
            )
            candidates = _book_entries_for(str(book.id), party_entries)
            opening_gl = candidates[0] if candidates else None
            _add_book_entry(
                existing_opening,
                book=book,
                amount=(payment_sign * total * rate).quantize(_book_quantum(str(book.currency or payment_currency))),
                gl_entry=opening_gl,
                account_id=payment_account_id,
            )


def _book_control_account_id(
    company: str,
    document_type: str,
    document_id: str,
    party_id: str | None,
    cache: ARAPOpenItem | None,
) -> str | None:
    """Resuelve la cuenta de control desde la proyección o el GL histórico."""
    if cache is not None and cache.account_id:
        return str(cache.account_id)
    return _party_account_from_gl(company, document_type, document_id, party_id or "")


def _process_payment_reference(
    document: PaymentEntry,
    reference: PaymentReference,
    party_entries: list[GLEntry],
    payment_currency: str,
    payment_date: date,
    payment_sign: Decimal,
) -> list[ARAPLedgerEntry]:
    """Procesa una referencia individual de un pago."""
    if not reference.allocated_amount or not reference.reference_id:
        return []
    target = database.session.get(
        SalesInvoice if str(reference.reference_type).startswith("sales_") else PurchaseInvoice, reference.reference_id
    )
    if target is None:
        return []
    _lock_document_revaluations(str(document.company), _document_type(target), str(target.id), payment_date)
    already_applied = database.session.execute(
        select(ARAPLedgerEntry)
        .where(
            ARAPLedgerEntry.document_type == _document_type(target),
            ARAPLedgerEntry.document_id == str(target.id),
            ARAPLedgerEntry.event_type == "allocation",
            ARAPLedgerEntry.reference_type == "payment_entry",
            ARAPLedgerEntry.reference_id == str(document.id),
            ARAPLedgerEntry.is_reversal.is_(False),
        )
        .order_by(ARAPLedgerEntry.id)
        .limit(1)
    ).scalar_one_or_none()
    if already_applied is not None:
        return []
    amount = _decimal(reference.allocated_amount)
    target_cache = database.session.execute(
        select(ARAPOpenItem)
        .where(
            ARAPOpenItem.document_type == _document_type(target),
            ARAPOpenItem.document_id == str(target.id),
            ARAPOpenItem.unallocated_amount > 0,
        )
        .order_by(ARAPOpenItem.id)
        .limit(1)
    ).scalar_one_or_none()
    target_economic_line_id = str(target_cache.economic_line_id if target_cache is not None else target.id)
    if target_cache is not None:
        target_direction = target_cache.direction
    elif _is_return_document(target):
        target_direction = "credit"
    else:
        target_direction = "debit"
    target_delta = -amount if target_direction == "debit" else amount
    target_movement = _new_movement(
        target,
        amount=target_delta,
        event_type="allocation",
        options=MovementOptions(
            reference_type="payment_entry",
            reference_id=str(document.id),
            economic_line_id=target_economic_line_id,
            posting_date=payment_date,
            voucher_type="payment_entry",
            voucher_id=str(document.id),
        ),
    )
    movements = [target_movement]
    if target_cache is not None:
        _decrease_open_item_cache(target_cache.id, amount)
    # El GL libera la cuenta de control por el valor en libros del documento
    # (tasa de registro), no por la tasa del dia del pago. La asignacion
    # documental del subledger debe reembolsar ese mismo valor en libros para
    # que la matriz AR/AP contra GL permanezca reconciliada cuando el pago se
    # hace a una tasa distinta de la factura.
    document_rate_date = getattr(target, "posting_date", None) or payment_date
    target_account_id = _book_control_account_id(
        str(document.company), _document_type(target), str(target.id), _party_id(target), target_cache
    )
    for book in _active_books(str(document.company)):
        target_currency = str(_currency(target) or reference.currency or payment_currency)
        target_rate = _book_exchange_rate(
            str(document.company),
            target_currency,
            str(book.currency or target_currency),
            document_rate_date,
            _decimal(target.exchange_rate),
        )
        book_amount = (target_delta * target_rate).quantize(_book_quantum(str(book.currency or target_currency)))
        candidates = _book_entries_for(str(book.id), party_entries)
        _add_book_entry(
            target_movement,
            book=book,
            amount=book_amount,
            gl_entry=candidates[0] if candidates else None,
            account_id=target_account_id,
        )
    applied = _new_movement(
        document,
        amount=-payment_sign * _payment_reference_amount(reference),
        event_type="allocation",
        options=MovementOptions(
            reference_type=str(reference.reference_type),
            reference_id=str(reference.reference_id),
            economic_line_id=str(document.id),
        ),
    )
    movements.append(applied)
    payment_account_id = str(getattr(party_entries[0], "account_id", None) or "") if party_entries else None
    _add_payment_reference_book_entries(
        movement=applied,
        document=document,
        reference=reference,
        payment_currency=payment_currency,
        payment_date=payment_date,
        payment_sign=payment_sign,
        payment_account_id=payment_account_id,
    )
    return movements


def _payment_reference_amount(reference: PaymentReference) -> Decimal:
    """Resolve the payment-currency amount recorded for an allocation."""
    return _decimal(reference.payment_amount or reference.allocated_amount)


def _add_payment_reference_book_entries(
    *,
    movement: ARAPLedgerEntry,
    document: PaymentEntry,
    reference: PaymentReference,
    payment_currency: str,
    payment_date: date,
    payment_sign: Decimal,
    payment_account_id: str | None = None,
) -> None:
    """Add a payment allocation entry in every active book currency."""
    payment_amount = _payment_reference_amount(reference)
    for book in _active_books(str(document.company)):
        rate = _book_exchange_rate(
            str(document.company),
            payment_currency,
            str(book.currency or payment_currency),
            payment_date,
            _decimal(document.exchange_rate),
        )
        _add_book_entry(
            movement,
            book=book,
            amount=(-payment_sign * payment_amount * rate).quantize(_book_quantum(str(book.currency or payment_currency))),
            gl_entry=None,
            account_id=payment_account_id,
        )


@dataclass(frozen=True)
class _PaymentPostingContext:
    """Estado consolidado para registrar la apertura documental de un pago.

    Centraliza los datos que el orquestador y los helpers comparten para evitar
    pasar siete argumentos por posicion y mantener ``post_payment_ar_ap`` como
    un orquestador delgado.
    """

    document: PaymentEntry
    party_entries: list[GLEntry]
    references: list[PaymentReference]
    total: Decimal
    payment_sign: Decimal
    payment_currency: str
    payment_date: date
    payment_account_id: str

    @property
    def consumed_cash(self) -> Decimal:
        """Importe total aplicado por las referencias del pago."""
        return sum(
            (
                _decimal(reference.payment_amount or reference.allocated_amount)
                for reference in self.references
                if payment_reference_affects_arap(reference.flow_source_type, reference.reference_type)
            ),
            Decimal("0"),
        )


def _load_payment_references(document: PaymentEntry) -> list[PaymentReference]:
    """Carga referencias con relación canónica activa para el subledger."""
    from cacao_accounting.document_flow.payment import list_active_payment_references

    return list_active_payment_references(document)


def _find_existing_payment_opening(document: PaymentEntry) -> ARAPLedgerEntry | None:
    """Devuelve la apertura del pago si ya existe y no esta revertida."""
    return database.session.execute(
        select(ARAPLedgerEntry)
        .where(
            ARAPLedgerEntry.document_type == "payment_entry",
            ARAPLedgerEntry.document_id == str(document.id),
            ARAPLedgerEntry.event_type == "opening",
            ARAPLedgerEntry.is_reversal.is_(False),
        )
        .order_by(ARAPLedgerEntry.id)
        .limit(1)
    ).scalar_one_or_none()


def _has_postable_payment_context(document: PaymentEntry, references: list[PaymentReference]) -> bool:
    """Indica si un pago tiene referencias o un tercero que justifique el posting."""
    return bool(references) or _party_id(document) is not None


def _build_payment_posting_context(
    document: PaymentEntry, references: list[PaymentReference], entries: Iterable[GLEntry]
) -> _PaymentPostingContext:
    """Consolida los datos documentales del pago para el posting."""
    party_entries = _party_gl_entries(entries, _party_id(document))
    payment_account_id = str(getattr(party_entries[0], "account_id", None) or "") if party_entries else ""
    payment_amount = _decimal(document.paid_amount or document.received_amount)
    reference_amount = sum(
        (
            _decimal(reference.payment_amount or reference.allocated_amount)
            for reference in references
            if payment_reference_affects_arap(reference.flow_source_type, reference.reference_type)
        ),
        Decimal("0"),
    )
    return _PaymentPostingContext(
        document=document,
        party_entries=party_entries,
        references=references,
        total=max(payment_amount, reference_amount),
        payment_sign=_payment_party_sign(document),
        payment_currency=str(_currency(document) or ""),
        payment_date=getattr(document, "posting_date", None) or date.today(),
        payment_account_id=payment_account_id,
    )


def _create_payment_opening_movement(context: _PaymentPostingContext) -> ARAPLedgerEntry:
    """Crea el movimiento de apertura del pago con el signo correspondiente."""
    movement = _new_movement(
        context.document,
        amount=context.payment_sign * context.total,
        event_type="opening",
        options=MovementOptions(economic_line_id=str(context.document.id)),
    )
    database.session.flush()
    return movement


def _record_payment_open_item_cache(movement: ARAPLedgerEntry, context: _PaymentPostingContext) -> None:
    """Actualiza el cache ARAPOpenItem del pago con la porcion no consumida."""
    if not context.payment_account_id:
        return
    unallocated = max(context.total - context.consumed_cash, Decimal("0"))
    _upsert_open_item_cache(
        movement=movement,
        amount=context.total,
        direction="debit" if movement.document_amount > 0 else "credit",
        account_id=context.payment_account_id,
        economic_line_id=str(context.document.id),
        unallocated_amount=unallocated,
    )


def _value_payment_movement_in_books(
    movement: ARAPLedgerEntry,
    context: _PaymentPostingContext,
    *,
    associate_opening_gl: bool,
) -> None:
    """Itera los libros activos, resuelve la tasa snapshot y registra el book entry.

    Cuando ``associate_opening_gl`` es verdadero y el primer candidato GL
    pertenece al libro actual, ese GL se asocia al book entry de apertura;
    cuando es falso (hay references) el GL queda ``None``.
    """
    document = context.document
    signed_amount = context.payment_sign * context.total
    for book in _active_books(str(document.company)):
        rate = _book_exchange_rate(
            str(document.company),
            context.payment_currency,
            str(book.currency or context.payment_currency),
            context.payment_date,
            _decimal(document.exchange_rate),
        )
        gl_entry: GLEntry | None = None
        if associate_opening_gl:
            candidates = _book_entries_for(str(book.id), context.party_entries)
            gl_entry = candidates[0] if candidates else None
        _add_book_entry(
            movement,
            book=book,
            amount=(signed_amount * rate).quantize(_book_quantum(str(book.currency or context.payment_currency))),
            gl_entry=gl_entry,
            account_id=context.payment_account_id or None,
        )


def post_payment_ar_ap(document: PaymentEntry, entries: Iterable[GLEntry]) -> list[ARAPLedgerEntry]:
    """Registra el saldo propio del pago y sus aplicaciones documentales."""
    references = _load_payment_references(document)
    if not _has_postable_payment_context(document, references):
        return []
    existing_opening = _find_existing_payment_opening(document)
    if existing_opening is not None:
        _populate_existing_payment_opening_books(
            existing_opening,
            document,
            entries,
            _decimal(document.paid_amount or document.received_amount),
            _payment_party_sign(document),
        )
        return [existing_opening]
    context = _build_payment_posting_context(document, references, entries)
    movements: list[ARAPLedgerEntry] = []
    if context.total:
        opening = _create_payment_opening_movement(context)
        movements.append(opening)
        _record_payment_open_item_cache(opening, context)
        _value_payment_movement_in_books(opening, context, associate_opening_gl=not references)
    movements += [
        movement
        for reference in references
        for movement in _process_payment_reference(
            document,
            reference,
            context.party_entries,
            context.payment_currency,
            context.payment_date,
            context.payment_sign,
        )
    ]
    return movements


def _resolve_application_target_item(
    company: str,
    document: Any,
    document_type: str,
    document_currency: str,
    party_type: str,
    party_id: str,
    target_ledger_type: str,
    amount: Decimal,
    allocation_date: date,
) -> tuple[ARAPLedgerEntry, ARAPOpenItem | None, list[ARAPLedgerEntry]]:
    """Resuelve la apertura y el item cacheado del documento destino."""
    target_opening = database.session.execute(
        select(ARAPLedgerEntry)
        .where(
            ARAPLedgerEntry.company == company,
            ARAPLedgerEntry.document_type == document_type,
            ARAPLedgerEntry.document_id == str(document.id),
            ARAPLedgerEntry.event_type == "opening",
            ARAPLedgerEntry.is_reversal.is_(False),
        )
        .order_by(ARAPLedgerEntry.posting_date, ARAPLedgerEntry.id)
        .limit(1)
    ).scalar_one_or_none()
    target_cache = database.session.execute(
        select(ARAPOpenItem)
        .where(
            ARAPOpenItem.company == company,
            ARAPOpenItem.document_type == document_type,
            ARAPOpenItem.document_id == str(document.id),
            ARAPOpenItem.unallocated_amount > 0,
        )
        .order_by(ARAPOpenItem.id)
        .limit(1)
    ).scalar_one_or_none()
    new_movements: list[ARAPLedgerEntry] = []
    if target_opening is None:
        opening_amount = _document_amount(document) or amount
        signed_target = -opening_amount if _is_return_document(document) else opening_amount
        target_opening = _new_movement(
            document,
            amount=signed_target,
            event_type="opening",
            options=MovementOptions(
                ledger_type=target_ledger_type,
                party_type=party_type,
                party_id=party_id,
                currency=document_currency,
                document_type=document_type,
                document_id=str(document.id),
                economic_line_id=str(getattr(document, "id", "")),
                posting_date=getattr(document, "posting_date", None) or allocation_date,
                voucher_type=document_type,
                voucher_id=str(document.id),
            ),
        )
        target_account_id = _book_control_account_id(company, document_type, str(document.id), party_id, target_cache)
        _add_synthetic_opening_books(
            target_opening,
            party_id,
            _decimal(getattr(document, "exchange_rate", None)),
            account_id=target_account_id,
        )
        new_movements.append(target_opening)
    if target_cache is None:
        target_cache = _cache_for_movement(target_opening)
        if target_cache is None:
            account_id = _party_account_from_gl(company, document_type, str(document.id), party_id)
            if account_id:
                target_cache = _upsert_open_item_cache(
                    movement=target_opening,
                    amount=abs(_decimal(target_opening.document_amount)),
                    direction="debit" if _decimal(target_opening.document_amount) > 0 else "credit",
                    account_id=account_id,
                    economic_line_id=str(target_opening.economic_line_id or document.id),
                )
    return target_opening, target_cache, new_movements


def _resolve_application_payment_item(
    company: str,
    payment: PaymentEntry,
    payment_type: str,
    payment_id: str,
    payment_currency: str,
    party_type: str,
    party_id: str,
    target_ledger_type: str,
    consumed: Decimal,
    allocation_date: date,
) -> tuple[ARAPLedgerEntry, ARAPOpenItem | None, list[ARAPLedgerEntry]]:
    """Resuelve la apertura y el item cacheado del pago."""
    payment_opening = database.session.execute(
        select(ARAPLedgerEntry)
        .where(
            ARAPLedgerEntry.company == company,
            ARAPLedgerEntry.document_type == payment_type,
            ARAPLedgerEntry.document_id == payment_id,
            ARAPLedgerEntry.event_type == "opening",
            ARAPLedgerEntry.is_reversal.is_(False),
        )
        .order_by(ARAPLedgerEntry.posting_date, ARAPLedgerEntry.id)
        .limit(1)
    ).scalar_one_or_none()
    payment_cache = database.session.execute(
        select(ARAPOpenItem)
        .where(
            ARAPOpenItem.company == company,
            ARAPOpenItem.document_type == payment_type,
            ARAPOpenItem.document_id == payment_id,
            ARAPOpenItem.unallocated_amount > 0,
        )
        .order_by(ARAPOpenItem.id)
        .limit(1)
    ).scalar_one_or_none()
    payment_total = _decimal(payment.paid_amount or payment.received_amount)
    payment_sign = _payment_party_sign(payment)
    if consumed > payment_total:
        raise ValueError(_("La aplicación excede el saldo nominal del pago."))
    new_movements: list[ARAPLedgerEntry] = []
    if payment_opening is None:
        payment_opening = _new_movement(
            payment,
            amount=payment_sign * payment_total,
            event_type="opening",
            options=MovementOptions(
                ledger_type=target_ledger_type,
                party_type=party_type,
                party_id=party_id,
                currency=payment_currency,
                document_type=payment_type,
                document_id=payment_id,
                economic_line_id=payment_id,
                posting_date=getattr(payment, "posting_date", None) or allocation_date,
                voucher_type=payment_type,
                voucher_id=payment_id,
            ),
        )
        payment_account_id = _book_control_account_id(company, payment_type, payment_id, party_id, payment_cache)
        _add_synthetic_opening_books(
            payment_opening,
            party_id,
            _decimal(getattr(payment, "exchange_rate", None)),
            account_id=payment_account_id,
        )
        new_movements.append(payment_opening)
    if payment_cache is None:
        payment_cache = _cache_for_movement(payment_opening)
        if payment_cache is None:
            account_id = _party_account_from_gl(company, payment_type, payment_id, party_id)
            if account_id:
                payment_cache = _upsert_open_item_cache(
                    movement=payment_opening,
                    amount=payment_total,
                    direction="debit" if payment_opening.document_amount > 0 else "credit",
                    account_id=account_id,
                    economic_line_id=payment_id,
                    unallocated_amount=payment_total,
                )
    return payment_opening, payment_cache, new_movements


@dataclass(frozen=True)
class ApplicationMovementContext:
    """Datos de una aplicacion pago-documento para el subledger AR/AP."""

    company: str
    payment: PaymentEntry
    document: Any
    document_type: str
    payment_type: str
    payment_id: str
    document_currency: str
    payment_currency: str
    party_type: str
    party_id: str
    target_ledger_type: str
    amount: Decimal
    consumed: Decimal
    allocation_date: date
    reference_type: str | None
    target_opening: ARAPLedgerEntry
    payment_opening: ARAPLedgerEntry
    target_cache: ARAPOpenItem | None
    payment_cache: ARAPOpenItem | None
    application_id: str | None = None


def _application_book_rate(
    open_item: ARAPOpenItem | None,
    opening: ARAPLedgerEntry | None,
    book: Book,
    *,
    company: str,
    currency: str,
    allocation_date: date,
    fallback: Decimal,
) -> Decimal:
    """Tasa histórica del open item, con respaldo solo si falta el snapshot.

    La aplicación posterior no debe revalorizar el documento a la fecha de
    pago: se conserva la tasa registrada al abrir el documento o al consumir
    sus aplicaciones previas (#1545).
    """
    rate = _open_item_book_exchange_rate(open_item, book) if open_item is not None else None
    if rate is None and opening is not None:
        rate = _movement_book_exchange_rate(opening, book)
    if rate is not None:
        return rate
    return _book_exchange_rate(company, currency, str(book.currency or currency), allocation_date, fallback)


def _application_control_account(opening: ARAPLedgerEntry, book: Book, cache: ARAPOpenItem | None) -> str:
    """Resuelve la cuenta de control AR/AP usada por la apertura del libro."""
    book_row = database.session.execute(
        select(ARAPLedgerBookEntry).where(
            ARAPLedgerBookEntry.ledger_entry_id == opening.id,
            ARAPLedgerBookEntry.ledger_id == book.id,
        )
    ).scalar_one_or_none()
    gl_entry_id = getattr(book_row, "gl_entry_id", None)
    if gl_entry_id:
        gl_entry = database.session.get(GLEntry, gl_entry_id)
        if gl_entry is not None and gl_entry.account_id:
            return str(gl_entry.account_id)
    if cache is not None and cache.account_id:
        return str(cache.account_id)
    raise ValueError(_("No se pudo determinar la cuenta de control AR/AP para la diferencia cambiaria."))


def _realized_exchange_account_id(company: str, *, is_gain: bool) -> str:
    """Resuelve la cuenta realizada de ganancia o pérdida configurada."""
    from cacao_accounting.contabilidad.posting_service import _company_defaults

    defaults = _company_defaults(company)
    attribute = "exchange_gain_account_id" if is_gain else "exchange_loss_account_id"
    account_id = getattr(defaults, attribute, None) if defaults is not None else None
    if not account_id:
        message = (
            _("No existe cuenta de ganancia cambiaria realizada configurada.")
            if is_gain
            else _("No existe cuenta de pérdida cambiaria realizada configurada.")
        )
        raise ValueError(message)
    return str(account_id)


def _realized_control_amounts(ledger_type: str, difference: Decimal) -> tuple[Decimal, Decimal]:
    """Devuelve débito y crédito del control en el sentido del subledger."""
    if ledger_type == "AR":
        return (
            difference if difference > 0 else Decimal("0"),
            -difference if difference < 0 else Decimal("0"),
        )
    return (
        -difference if difference < 0 else Decimal("0"),
        difference if difference > 0 else Decimal("0"),
    )


def _realized_exchange_entries(
    context: ApplicationMovementContext,
    book: Book,
    difference: Decimal,
    control_account_id: str,
) -> list[GLEntry]:
    """Asienta en GL la diferencia cambiaria realizada de un libro.

    La cuenta de control se mueve en el mismo sentido que el subledger y la
    contrapartida va a ganancia o pérdida realizada. Ambas líneas quedan en la
    moneda del libro y cuelgan del comprobante del pago para que su anulación
    revierta también la diferencia.
    """
    from cacao_accounting.contabilidad.posting_service import _find_period_ids

    ledger_type = str(context.target_ledger_type).upper()
    is_gain = (ledger_type == "AR" and difference > 0) or (ledger_type == "AP" and difference < 0)
    fx_account_id = _realized_exchange_account_id(context.company, is_gain=is_gain)
    control_account = database.session.get(Accounts, control_account_id)
    fx_account = database.session.get(Accounts, fx_account_id)
    if control_account is None or fx_account is None:
        raise ValueError(_("La cuenta contable de la diferencia cambiaria no existe."))
    period_id, fiscal_year_id = _find_period_ids(context.company, context.allocation_date)
    book_currency = str(book.currency or context.document_currency)
    common = {
        "company": context.company,
        "ledger_id": book.id,
        "posting_date": context.allocation_date,
        "company_currency": book_currency,
        "account_currency": book_currency,
        "exchange_rate": Decimal("1"),
        "voucher_type": context.payment_type,
        "voucher_id": context.payment_id,
        "reference_type": "realized_exchange",
        "reference_name": str(context.document.id),
        "fiscal_year_id": fiscal_year_id,
        "accounting_period_id": period_id,
    }
    control_debit, control_credit = _realized_control_amounts(ledger_type, difference)
    control_entry = GLEntry(
        **common,
        account_id=control_account.id,
        account_code=control_account.code,
        debit=control_debit,
        credit=control_credit,
        party_type=context.party_type,
        party_id=context.party_id,
    )
    fx_entry = GLEntry(
        **common,
        account_id=fx_account.id,
        account_code=fx_account.code,
        debit=control_credit,
        credit=control_debit,
    )
    return [control_entry, fx_entry]


def _lock_document_revaluations(company: str, document_type: str, document_id: str, at_date: date) -> None:
    """Serialize application with reversal of revaluations affecting its source."""
    from cacao_accounting.database import ExchangeRevaluation, ExchangeRevaluationItem

    database.session.execute(
        select(ExchangeRevaluation.id)
        .join(ExchangeRevaluationItem, ExchangeRevaluationItem.revaluation_id == ExchangeRevaluation.id)
        .where(
            ExchangeRevaluation.company == company,
            ExchangeRevaluation.status == "posted",
            func.coalesce(ExchangeRevaluation.run_date, ExchangeRevaluation.posting_date) <= at_date,
            ExchangeRevaluationItem.source_document_type == document_type,
            ExchangeRevaluationItem.source_document_id == document_id,
        )
        .order_by(ExchangeRevaluation.id)
        .with_for_update(of=ExchangeRevaluation)
    ).all()


def _build_application_movements(context: ApplicationMovementContext) -> list[ARAPLedgerEntry]:
    """Crea los movimientos de asignacion y actualiza las valoraciones por libro."""
    _lock_document_revaluations(context.company, context.document_type, str(context.document.id), context.allocation_date)
    _lock_document_revaluations(context.company, context.payment_type, context.payment_id, context.allocation_date)
    payment_sign = _payment_party_sign(context.payment)
    if context.target_cache is not None:
        target_direction = context.target_cache.direction
    elif _decimal(context.target_opening.document_amount) > 0:
        target_direction = "debit"
    else:
        target_direction = "credit"
    target_delta = -context.amount if target_direction == "debit" else context.amount
    reference_type = "monetary_note_application" if context.application_id else context.payment_type
    reference_id = context.application_id or context.payment_id
    already_applied = database.session.execute(
        select(ARAPLedgerEntry)
        .where(
            ARAPLedgerEntry.document_type == context.document_type,
            ARAPLedgerEntry.document_id == str(context.document.id),
            ARAPLedgerEntry.event_type == "allocation",
            ARAPLedgerEntry.reference_type == reference_type,
            ARAPLedgerEntry.reference_id == reference_id,
            ARAPLedgerEntry.is_reversal.is_(False),
        )
        .order_by(ARAPLedgerEntry.id)
        .limit(1)
    ).scalar_one_or_none()
    if already_applied is not None:
        return []
    target_ledger_type = context.target_cache.ledger_type if context.target_cache is not None else context.target_ledger_type
    target_economic_line_id = (
        context.target_cache.economic_line_id if context.target_cache is not None else context.target_opening.economic_line_id
    )
    target_movement = _new_movement(
        context.payment,
        amount=target_delta,
        event_type="allocation",
        options=MovementOptions(
            reference_type=reference_type,
            reference_id=reference_id,
            ledger_type=target_ledger_type,
            party_type=context.party_type,
            party_id=context.party_id,
            currency=context.document_currency,
            document_type=context.document_type,
            document_id=str(context.document.id),
            economic_line_id=target_economic_line_id,
            posting_date=context.allocation_date,
            voucher_type=context.payment_type,
            voucher_id=context.payment_id,
        ),
    )
    payment_movement = _new_movement(
        context.payment,
        amount=-payment_sign * context.consumed,
        event_type="allocation",
        options=MovementOptions(
            reference_type=context.reference_type or context.document_type,
            reference_id=str(context.document.id),
            ledger_type=target_ledger_type,
            party_type=context.party_type,
            party_id=context.party_id,
            currency=context.payment_currency,
            document_type=context.payment_type,
            document_id=context.payment_id,
            economic_line_id=context.payment_id,
            posting_date=context.allocation_date,
            voucher_type=context.payment_type,
            voucher_id=context.payment_id,
        ),
    )
    movements = [target_movement, payment_movement]
    fx_entries: list[GLEntry] = []
    for book in _active_books(context.company):
        target_rate = _application_book_rate(
            context.target_cache,
            context.target_opening,
            book,
            company=context.company,
            currency=context.document_currency,
            allocation_date=context.allocation_date,
            fallback=_decimal(getattr(context.document, "exchange_rate", None)),
        )
        payment_rate = _application_book_rate(
            context.payment_cache,
            context.payment_opening,
            book,
            company=context.company,
            currency=context.payment_currency,
            allocation_date=context.allocation_date,
            fallback=_decimal(getattr(context.payment, "exchange_rate", None)),
        )
        book_quantum = _book_quantum(str(book.currency or context.document_currency))
        target_book_amount = (target_delta * target_rate).quantize(book_quantum)
        payment_book_amount = (-payment_sign * context.consumed * payment_rate).quantize(book_quantum)
        target_book_account_id = _application_control_account(context.target_opening, book, context.target_cache)
        payment_book_account_id = _application_control_account(context.payment_opening, book, context.payment_cache)
        _add_book_entry(
            target_movement,
            book=book,
            amount=target_book_amount,
            gl_entry=None,
            account_id=target_book_account_id,
        )
        _add_book_entry(
            payment_movement,
            book=book,
            amount=payment_book_amount,
            gl_entry=None,
            account_id=payment_book_account_id,
        )
        difference = target_book_amount + payment_book_amount
        if difference:
            fx_entries.extend(_realized_exchange_entries(context, book, difference, target_book_account_id))
    if fx_entries:
        database.session.add_all(fx_entries)
        database.session.flush()
    if context.target_cache is not None:
        _consume_open_item_cache(context.target_cache, context.amount)
    if context.payment_cache is not None:
        _consume_open_item_cache(context.payment_cache, context.consumed)
    return movements


def _lock_and_validate_application_caches(
    target_cache: ARAPOpenItem | None,
    payment_cache: ARAPOpenItem | None,
    amount: Decimal,
    consumed: Decimal,
) -> tuple[ARAPOpenItem | None, ARAPOpenItem | None]:
    """Lock shared balances and reject applications exceeding either balance."""
    locked_caches = _lock_open_item_caches(target_cache, payment_cache)
    if target_cache is not None:
        target_cache = locked_caches.get(str(target_cache.id))
        if target_cache is None or amount > _decimal(target_cache.unallocated_amount):
            raise ValueError(_("La aplicación excede el saldo pendiente del documento."))
    if payment_cache is not None:
        payment_cache = locked_caches.get(str(payment_cache.id))
        if payment_cache is None or consumed > _decimal(payment_cache.unallocated_amount):
            raise ValueError(_("La aplicación excede el saldo disponible del pago."))
    return target_cache, payment_cache


def post_payment_application_ar_ap(
    payment: PaymentEntry,
    document: Any,
    *,
    document_amount: Decimal,
    payment_amount: Decimal,
    allocation_date: date,
    reference_type: str | None = None,
) -> list[ARAPLedgerEntry]:
    """Registra una aplicación posterior de pago en el ledger documental."""
    _reserve_sqlite_open_item_writer()
    amount = _decimal(document_amount)
    consumed = _decimal(payment_amount)
    if amount <= 0 or consumed <= 0:
        raise ValueError(_("La aplicación AP/AR requiere importes positivos."))
    locked_payment = _lock_payment_application_headers(payment, document)
    if locked_payment is None or getattr(locked_payment, "docstatus", 0) != 1:
        raise ValueError(_("El pago/anticipo debe estar aprobado."))
    payment = locked_payment
    company = str(getattr(payment, "company", None) or getattr(document, "company", None) or "")
    party_type = str(getattr(payment, "party_type", None) or "").lower()
    party_id = str(getattr(payment, "party_id", None) or "")
    if not company or party_type not in {"customer", "supplier"} or not party_id:
        raise ValueError(_("La aplicación AP/AR requiere compañía y tercero explícitos."))

    payment_type = "payment_entry"
    payment_id = str(payment.id)
    payment_currency = str(_currency(payment) or "")
    document_type = _document_type(document)
    document_currency = str(_currency(document) or payment_currency)
    if not payment_currency or not document_currency:
        raise ValueError(_("La aplicación AP/AR requiere monedas explícitas."))
    # La frontera del subledger recibe importes de flujos con tasas de 9
    # decimales: se ajustan a la precisión de su moneda antes de persistirse.
    amount = amount.quantize(_book_quantum(document_currency), rounding=ROUND_HALF_EVEN)
    consumed = consumed.quantize(_book_quantum(payment_currency), rounding=ROUND_HALF_EVEN)
    if amount <= 0 or consumed <= 0:
        raise ValueError(_("La aplicación AP/AR requiere importes positivos."))

    target_ledger_type = "AR" if party_type == "customer" else "AP"
    target_party_id = str(_party_id(document) or party_id)
    if target_party_id != party_id:
        raise ValueError(_("El documento y el pago deben pertenecer al mismo tercero."))

    movements: list[ARAPLedgerEntry] = []
    target_opening, target_cache, target_new_movements = _resolve_application_target_item(
        company, document, document_type, document_currency, party_type, party_id, target_ledger_type, amount, allocation_date
    )
    movements.extend(target_new_movements)
    payment_opening, payment_cache, payment_new_movements = _resolve_application_payment_item(
        company,
        payment,
        payment_type,
        payment_id,
        payment_currency,
        party_type,
        party_id,
        target_ledger_type,
        consumed,
        allocation_date,
    )
    movements.extend(payment_new_movements)
    target_cache, payment_cache = _lock_and_validate_application_caches(target_cache, payment_cache, amount, consumed)
    alloc_movements = _build_application_movements(
        ApplicationMovementContext(
            company=company,
            payment=payment,
            document=document,
            document_type=document_type,
            payment_type=payment_type,
            payment_id=payment_id,
            document_currency=document_currency,
            payment_currency=payment_currency,
            party_type=party_type,
            party_id=party_id,
            target_ledger_type=target_ledger_type,
            amount=amount,
            consumed=consumed,
            allocation_date=allocation_date,
            reference_type=reference_type,
            target_opening=target_opening,
            payment_opening=payment_opening,
            target_cache=target_cache,
            payment_cache=payment_cache,
        )
    )
    movements.extend(alloc_movements)
    return movements


def post_monetary_note_application(note: Any, document: Any, relation: Any, *, note_amount: Decimal, at_date: date) -> None:
    """Append both sides of a credit application using historical book values."""
    existing = database.session.scalar(
        select(ARAPLedgerEntry.id)
        .where(
            ARAPLedgerEntry.reference_type == "monetary_note_application",
            ARAPLedgerEntry.reference_id == str(relation.id),
            ARAPLedgerEntry.document_type == _document_type(document),
            ARAPLedgerEntry.document_id == str(document.id),
        )
        .limit(1)
    )
    if existing:
        return
    company = str(note.company)
    party_type = "customer" if _ledger_type(note) == "AR" else "supplier"
    party_id = str(_party_id(note))
    ledger_type = _ledger_type(note)
    amount = _decimal(relation.amount)
    target_opening, target_cache, _ = _resolve_application_target_item(
        company,
        document,
        _document_type(document),
        _currency(document),
        party_type,
        party_id,
        ledger_type,
        amount,
        at_date,
    )
    note_opening, note_cache, _ = _resolve_application_target_item(
        company,
        note,
        _document_type(note),
        _currency(note),
        party_type,
        party_id,
        ledger_type,
        note_amount,
        at_date,
    )
    target_cache, note_cache = _lock_and_validate_application_caches(target_cache, note_cache, amount, note_amount)
    payment_view = SimpleNamespace(
        id=note.id,
        company=company,
        document_type=_document_type(note),
        transaction_currency=_currency(note),
        base_currency=note.base_currency,
        exchange_rate=note.exchange_rate,
        posting_date=note.posting_date,
        document_no=note.document_no,
        party_type=party_type,
        party_id=party_id,
        payment_type="receive" if party_type == "customer" else "pay",
    )
    _build_application_movements(
        ApplicationMovementContext(
            company=company,
            payment=payment_view,
            document=document,
            document_type=_document_type(document),
            payment_type=_document_type(note),
            payment_id=str(note.id),
            document_currency=_currency(document),
            payment_currency=_currency(note),
            party_type=party_type,
            party_id=party_id,
            target_ledger_type=ledger_type,
            amount=amount,
            consumed=note_amount,
            allocation_date=at_date,
            reference_type=_document_type(document),
            target_opening=target_opening,
            payment_opening=note_opening,
            target_cache=target_cache,
            payment_cache=note_cache,
            application_id=str(relation.id),
        )
    )


def _cache_for_movement(movement: ARAPLedgerEntry) -> ARAPOpenItem | None:
    """Busca el snapshot de una línea económica ya abierta."""
    return database.session.execute(
        select(ARAPOpenItem)
        .where(
            ARAPOpenItem.document_type == movement.document_type,
            ARAPOpenItem.document_id == movement.document_id,
            ARAPOpenItem.economic_line_id == (movement.economic_line_id or movement.document_id),
        )
        .limit(1)
    ).scalar_one_or_none()


def _party_account_from_gl(company: str, document_type: str, document_id: str, party_id: str) -> str | None:
    """Obtiene la cuenta auxiliar desde una línea GL histórica."""
    return database.session.execute(
        select(GLEntry.account_id)
        .where(
            GLEntry.company == company,
            GLEntry.voucher_type == document_type,
            GLEntry.voucher_id == document_id,
            GLEntry.party_id == party_id,
        )
        .order_by(GLEntry.id)
        .limit(1)
    ).scalar_one_or_none()


def _journal_party_lines(document: ComprobanteContable) -> list[ComprobanteContableDetalle]:
    """Obtiene las líneas de tercero de un comprobante manual."""
    return list(
        database.session.execute(
            select(ComprobanteContableDetalle)
            .where(
                ComprobanteContableDetalle.transaction == "journal_entry",
                ComprobanteContableDetalle.transaction_id == document.id,
                ComprobanteContableDetalle.third_code.is_not(None),
            )
            .order_by(ComprobanteContableDetalle.order, ComprobanteContableDetalle.id)
        )
        .scalars()
        .all()
    )


def _journal_account(line: ComprobanteContableDetalle, company: str, entries: list[GLEntry]) -> Any:
    """Resuelve la cuenta de una línea manual por id, código o GL."""
    line_account = str(getattr(line, "account", None) or "")
    account = database.session.get(Accounts, line_account)
    if account is None and line_account:
        account = database.session.execute(
            select(Accounts).where(Accounts.entity == company, Accounts.code == line_account)
        ).scalar_one_or_none()
    if account is not None:
        return account
    economic_id = str(getattr(line, "economic_line_id", None) or line.id)
    gl = next((entry for entry in entries if str(getattr(entry, "economic_line_id", "")) == economic_id), None)
    return database.session.get(Accounts, getattr(gl, "account_id", None)) if gl else None


def _journal_line_signed_amount(line: ComprobanteContableDetalle, ledger_type: str) -> Decimal:
    """Normaliza debe/haber al signo documental AR/AP."""
    value = _decimal(getattr(line, "value", None))
    if ledger_type == "AP":
        return -value
    return value


def _resolve_journal_open_item_reference(
    line: ComprobanteContableDetalle, company: str, *, require_open: bool = True
) -> ARAPOpenItem | None:
    """Resolve one manual AP/AR line to its current open-item cache."""
    account = _journal_account(line, company, [])
    account_type = str(getattr(account, "account_type", "") or "").lower()
    if account_type not in {"receivable", "payable", "customer_advance", "supplier_advance"}:
        return None
    raw_party_type = str(getattr(line, "third_type", None) or "").lower()
    party_type = {"cliente": "customer", "proveedor": "supplier"}.get(raw_party_type, raw_party_type)
    party_id = str(getattr(line, "third_code", None) or "")
    # #2394: si el borrador guardó un open item explícito, solo esa identidad
    # puede resolverse; no se busca una línea hermana por documento.
    explicit_open_item_id = str(getattr(line, "reference_open_item_id", None) or "").strip()
    raw_reference_type = str(getattr(line, "reference_type", None) or "")
    if explicit_open_item_id:
        target = database.session.get(ARAPOpenItem, explicit_open_item_id)
        reference_type = (
            _normalize_journal_reference_type(raw_reference_type, party_type)
            if raw_reference_type
            else str(getattr(target, "document_type", "") or "")
        )
        _validate_journal_open_item_target(
            target,
            company=company,
            party_type=party_type,
            party_id=party_id,
            account_id=str(account.id),
            reference_type=reference_type,
            open_item_id=explicit_open_item_id,
            require_open=require_open,
        )
        return target
    reference_name = str(getattr(line, "reference_name", None) or getattr(line, "internal_reference_id", None) or "").strip()
    if not reference_name or not party_id or party_type not in {"customer", "supplier"}:
        return None
    target = database.session.get(ARAPOpenItem, reference_name)
    if target is None and raw_reference_type:
        target = _find_target_open_item(
            company=company,
            party_type=party_type,
            party_id=party_id,
            reference_type=_normalize_journal_reference_type(raw_reference_type, party_type),
            reference_name=reference_name,
            account_id=str(account.id),
        )
    if target is not None:
        reference_type = (
            _normalize_journal_reference_type(raw_reference_type, party_type)
            if raw_reference_type
            else str(target.document_type)
        )
        _validate_journal_open_item_target(
            target,
            company=company,
            party_type=party_type,
            party_id=party_id,
            account_id=str(account.id),
            reference_type=reference_type,
            require_open=require_open,
        )
    return target


def _resolve_journal_open_item_references(document: ComprobanteContable) -> list[ARAPOpenItem]:
    """Resolve all open item references and reversal sources for a journal."""
    company = str(document.entity)
    # #2394: la contrapartida de una reversión reactiva el saldo que la
    # asignación original consumió. Exigir que el destino siga abierto al
    # bloquearlo impediría revertir una aplicación que cerró el documento.
    require_open = not bool(getattr(document, "reversal_of", None))
    targets = [
        target
        for line in _journal_party_lines(document)
        if (target := _resolve_journal_open_item_reference(line, company, require_open=require_open)) is not None
    ]
    if document.reversal_of:
        targets.extend(
            database.session.execute(
                select(ARAPOpenItem).where(
                    ARAPOpenItem.document_type == "journal_entry",
                    ARAPOpenItem.document_id == str(document.reversal_of),
                )
            )
            .scalars()
            .all()
        )
    return targets


def _lock_source_document_headers(targets: Iterable[ARAPOpenItem], reversal_of: str | None) -> None:
    """Lock referenced source headers by table and ID before cache rows."""
    source_headers: dict[type[Any], set[str]] = {}
    for target in targets:
        if not target.document_id:
            continue
        definition = DOCUMENT_TYPES.get(normalize_doctype(str(target.document_type)))
        if definition is not None and definition.header_model is not None:
            source_headers.setdefault(definition.header_model, set()).add(str(target.document_id))
    if reversal_of:
        source_headers.setdefault(ComprobanteContable, set()).add(str(reversal_of))
    for header_model, document_ids in sorted(source_headers.items(), key=lambda item: item[0].__tablename__):
        database.session.execute(
            select(header_model)
            .where(header_model.id.in_(document_ids))
            .order_by(header_model.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalars().all()


def _lock_payment_application_headers(payment: PaymentEntry, document: Any) -> PaymentEntry | None:
    """Lock payment then target headers, returning its refreshed session instance."""
    locked_payment = None
    for source in (payment, document):
        if not getattr(source, "id", None):
            continue
        model = type(source)
        locked_source = database.session.execute(
            select(model).where(model.id == source.id).with_for_update().execution_options(populate_existing=True)
        ).scalar_one_or_none()
        if source is payment:
            locked_payment = locked_source
    return locked_payment


def lock_journal_open_item_references(document: ComprobanteContable) -> None:
    """Lock journal reference balances before posting takes other database locks."""
    targets = _resolve_journal_open_item_references(document)
    _lock_source_document_headers(targets, str(document.reversal_of) if document.reversal_of else None)
    _lock_open_item_caches(*targets)


def _find_target_open_item(
    *,
    company: str,
    party_type: str,
    party_id: str,
    reference_type: str,
    reference_name: str,
    account_id: str,
) -> ARAPOpenItem | None:
    """Resuelve una referencia por id o número en el cache rápido."""
    query = (
        select(ARAPOpenItem)
        .where(
            ARAPOpenItem.company == company,
            ARAPOpenItem.party_type == party_type,
            ARAPOpenItem.party_id == party_id,
            ARAPOpenItem.document_type == reference_type,
            ARAPOpenItem.unallocated_amount > 0,
        )
        .where((ARAPOpenItem.document_id == reference_name) | (ARAPOpenItem.document_no == reference_name))
    )
    targets = database.session.execute(query).scalars().all()
    if len(targets) == 1:
        return targets[0]
    if len(targets) > 1:
        return None
    from cacao_accounting.contabilidad.arap_allocation import list_open_items

    ledger_matches = [
        item
        for item in list_open_items(company=company, party_type=party_type, party_id=party_id)
        if item.document_type == reference_type
        and (item.document_id == reference_name or item.document_no == reference_name)
        and item.outstanding > 0
    ]
    if len(ledger_matches) != 1:
        return None
    item = ledger_matches[0]
    target = ARAPOpenItem(
        company=company,
        ledger_type=item.ledger_type or ("AR" if party_type == "customer" else "AP"),
        party_type=party_type,
        party_id=party_id,
        account_id=account_id,
        document_type=item.document_type,
        document_id=item.document_id,
        document_no=item.document_no,
        economic_line_id=item.economic_line_id or item.document_id,
        posting_date=item.posting_date or date.today(),
        currency=item.currency,
        original_amount=item.outstanding,
        unallocated_amount=item.outstanding,
        direction=item.direction or "debit",
    )
    database.session.add(target)
    database.session.flush()
    return target


def _normalize_journal_reference_type(value: str, party_type: str) -> str:
    """Normaliza los tipos de referencia del comprobante contable."""
    normalized = value.strip().lower().replace(" ", "_")
    normalized = {
        "factura": "invoice",
        "invoice": "invoice",
        "nota_debito": "debit_note",
        "debit_note": "debit_note",
        "nota_credito": "credit_note",
        "credit_note": "credit_note",
        "pago": "payment_entry",
        "payment": "payment_entry",
        "comprobante_contable": "journal_entry",
        "otro_comprobante_contable": "journal_entry",
    }.get(normalized, normalized)
    if normalized == "invoice":
        return "sales_invoice" if party_type == "customer" else "purchase_invoice"
    if normalized == "debit_note":
        return "sales_debit_note" if party_type == "customer" else "purchase_debit_note"
    if normalized == "credit_note":
        return "sales_credit_note" if party_type == "customer" else "purchase_credit_note"
    return normalized


def _apply_journal_open_item(
    *,
    document: ComprobanteContable,
    line: ComprobanteContableDetalle,
    source: ARAPLedgerEntry,
    source_cache: ARAPOpenItem,
    target: ARAPOpenItem,
    amount: Decimal,
    source_signed: Decimal,
    source_consumed: Decimal,
) -> ARAPLedgerEntry:
    """Registra la aplicación de una línea de diario a un open item."""
    del line
    posting_date = getattr(document, "date", None) or date.today()
    _lock_document_revaluations(str(document.entity), target.document_type, str(target.document_id), posting_date)
    if source_cache.direction == target.direction:
        raise ValueError(_("La referencia AP/AR debe tener sentido contrario al movimiento del diario."))
    _consume_open_item_cache(target, amount)
    target_delta = -amount if target.direction == "debit" else amount
    target_movement = _new_movement(
        document,
        amount=target_delta,
        event_type="allocation",
        options=MovementOptions(
            reference_type="journal_entry",
            reference_id=str(document.id),
            ledger_type=target.ledger_type,
            party_type=target.party_type,
            party_id=target.party_id,
            currency=target.currency,
            document_type=target.document_type,
            document_id=target.document_id,
            economic_line_id=target.economic_line_id,
            voucher_type="journal_entry",
            voucher_id=str(document.id),
        ),
    )
    source_allocation = _new_movement(
        document,
        amount=-source_consumed if source_signed > 0 else source_consumed,
        event_type="allocation",
        options=MovementOptions(
            reference_type=target.document_type,
            reference_id=target.document_id,
            ledger_type=source.ledger_type,
            party_type=source.party_type,
            party_id=source.party_id,
            currency=source.currency,
            document_type="journal_entry",
            economic_line_id=source.economic_line_id,
            voucher_type="journal_entry",
            voucher_id=str(document.id),
        ),
    )
    for book in _active_books(str(document.entity)):
        target_rate = _open_item_book_exchange_rate(target, book) or _book_exchange_rate(
            str(document.entity), target.currency, str(book.currency or target.currency), posting_date, Decimal("0")
        )
        source_rate = _movement_book_exchange_rate(source, book) or _book_exchange_rate(
            str(document.entity), source.currency, str(book.currency or source.currency), posting_date, Decimal("0")
        )
        _add_book_entry(
            target_movement,
            book=book,
            amount=target_delta * target_rate,
            gl_entry=None,
            account_id=target.account_id,
        )
        source_value = -source_consumed if source_signed > 0 else source_consumed
        _add_book_entry(
            source_allocation,
            book=book,
            amount=source_value * source_rate,
            gl_entry=None,
            account_id=source_cache.account_id,
        )
    _decrease_open_item_cache(source_cache.id, source_consumed)
    return source_allocation


def _validate_journal_open_item_target(
    target: ARAPOpenItem | None,
    *,
    company: str,
    party_type: str,
    party_id: str,
    account_id: str,
    reference_type: str,
    open_item_id: str = "",
    require_open: bool = True,
) -> None:
    """Valida compañía, tercero, cuenta, tipo y saldo del destino AP/AR.

    ``require_open=False`` conserva las validaciones de identidad pero admite
    un destino ya cerrado; solo lo usa el bloqueo previo de una reversión, que
    se limita a serializar el caché que la contrapartida va a reactivar.
    """
    if target is None:
        _raise_open_item_target_error(open_item_id)
    if target.party_type != party_type or str(target.party_id) != party_id:
        raise ValueError(_("El documento de referencia no pertenece al tercero de la línea."))
    invalid_scope = (
        str(target.company) != company or str(target.account_id) != str(account_id) or target.document_type != reference_type
    )
    if invalid_scope:
        _raise_open_item_target_error(open_item_id)
    if require_open and (target.status != "open" or _decimal(target.unallocated_amount) <= 0):
        _raise_open_item_target_error(open_item_id)


def _raise_open_item_target_error(open_item_id: str) -> None:
    """Informa un destino AP/AR ausente, ajeno o sin saldo disponible."""
    if open_item_id:
        raise ValueError(_("El open item explícito %(open_item_id)s ya no está abierto.") % {"open_item_id": open_item_id})
    raise ValueError(_("El documento de referencia AP/AR no tiene saldo abierto."))


def _journal_open_item_target(
    document: ComprobanteContable,
    *,
    party_type: str,
    party_id: str,
    account_id: str,
    reference_type: str,
    reference_name: str,
    open_item_id: str,
) -> ARAPOpenItem:
    """Resuelve la identidad explícita o, solo en referencias legacy, por documento.

    #2394: el ID explícito del borrador es autoritativo. Si dejó de estar
    abierto no se sustituye por otra línea del mismo documento.
    """
    if open_item_id:
        target = database.session.get(ARAPOpenItem, open_item_id)
        _validate_journal_open_item_target(
            target,
            company=str(document.entity),
            party_type=party_type,
            party_id=party_id,
            account_id=account_id,
            reference_type=reference_type,
            open_item_id=open_item_id,
        )
        assert target is not None
        return target
    target = database.session.get(ARAPOpenItem, reference_name) if reference_name else None
    if target is None:
        target = _find_target_open_item(
            company=str(document.entity),
            party_type=party_type,
            party_id=party_id,
            reference_type=reference_type,
            reference_name=reference_name,
            account_id=account_id,
        )
    _validate_journal_open_item_target(
        target,
        company=str(document.entity),
        party_type=party_type,
        party_id=party_id,
        account_id=account_id,
        reference_type=reference_type,
    )
    assert target is not None
    return target


def _process_journal_line_reference(
    document: ComprobanteContable,
    line: ComprobanteContableDetalle,
    party_type: str,
    party_id: str,
    account_id: str,
    currency: str,
    source: ARAPLedgerEntry,
    source_cache: ARAPOpenItem,
    source_signed: Decimal,
) -> ARAPLedgerEntry | None:
    """Procesa la referencia de una linea de diario y genera su aplicacion."""
    reference_type = (
        _normalize_journal_reference_type(str(getattr(line, "reference_type", None) or ""), party_type)
        if getattr(line, "reference_type", None)
        else ""
    )
    reference_name = str(
        getattr(line, "reference_name", None)
        or getattr(line, "internal_reference_id", None)
        or getattr(line, "reference_open_item_id", None)
        or ""
    ).strip()
    open_item_id = str(getattr(line, "reference_open_item_id", None) or "").strip()
    if not reference_type and not reference_name and not open_item_id:
        return None
    if not reference_type or not (reference_name or open_item_id):
        raise ValueError(_("La referencia AP/AR requiere tipo y documento."))
    target = _journal_open_item_target(
        document,
        party_type=party_type,
        party_id=party_id,
        account_id=account_id,
        reference_type=reference_type,
        reference_name=reference_name,
        open_item_id=open_item_id,
    )
    if target.party_type != party_type or str(target.party_id) != party_id:
        raise ValueError(_("El documento de referencia no pertenece al tercero de la línea."))
    locked_target: ARAPOpenItem | None = _lock_open_item_caches(target).get(str(target.id))
    if locked_target is None or _decimal(locked_target.unallocated_amount) <= 0:
        raise ValueError(_("El documento de referencia AP/AR no tiene saldo abierto."))
    target = locked_target
    _validate_journal_open_item_target(
        target,
        company=str(document.entity),
        party_type=party_type,
        party_id=party_id,
        account_id=account_id,
        reference_type=reference_type,
        open_item_id=open_item_id,
    )
    source_amount = abs(source_signed)
    if target.currency == currency:
        rate = Decimal("1")
    else:
        rate = _decimal(getattr(line, "reference_exchange_rate", None) or getattr(line, "exchange_rate", None))
        if rate <= 0:
            raise ValueError(_("La referencia AP/AR requiere una tasa positiva entre monedas."))
    amount = min(_decimal(target.unallocated_amount), source_amount / rate)
    amount = amount.quantize(_book_quantum(str(target.currency)), rounding=ROUND_HALF_EVEN)
    source_consumed = (amount * rate).quantize(_book_quantum(str(source.currency)), rounding=ROUND_HALF_EVEN)
    if amount <= 0 or source_consumed <= 0:
        raise ValueError(_("El documento de referencia AP/AR no tiene saldo disponible."))
    return _apply_journal_open_item(
        document=document,
        line=line,
        source=source,
        source_cache=source_cache,
        target=target,
        amount=amount,
        source_signed=source_signed,
        source_consumed=source_consumed,
    )


def _populate_journal_line_books(
    document: ComprobanteContable,
    entry_list: list[GLEntry],
    economic_line_id: str,
    ledger_type: str,
    source: ARAPLedgerEntry,
    reversal_source: ARAPLedgerEntry | None,
) -> None:
    """Agrega valoraciones por libro para una linea de comprobante contable."""
    for book in _active_books(str(document.entity)):
        candidates = [
            entry
            for entry in entry_list
            if str(getattr(entry, "ledger_id", None) or "") in {str(book.id), str(book.code)}
            and str(getattr(entry, "economic_line_id", None) or "") == economic_line_id
        ]
        if candidates:
            book_value = sum((_book_value_from_gl(entry, ledger_type) for entry in candidates), Decimal("0"))
            source_book = (
                next(
                    (row for row in cast(list[ARAPLedgerBookEntry], reversal_source.book_entries) if row.ledger_id == book.id),
                    None,
                )
                if reversal_source is not None
                else None
            )
            _add_book_entry(
                source,
                book=book,
                amount=book_value,
                gl_entry=candidates[0],
                is_reversal=reversal_source is not None,
                reversal_of=source_book,
            )


def _process_journal_party_line(
    document: ComprobanteContable,
    line: ComprobanteContableDetalle,
    entry_list: list[GLEntry],
) -> list[ARAPLedgerEntry]:
    """Procesa una linea individual con tercero de un comprobante contable."""
    account = _journal_account(line, str(document.entity), entry_list)
    account_type = str(getattr(account, "account_type", None) or "").lower()
    if account_type not in {"receivable", "payable", "customer_advance", "supplier_advance"}:
        return []
    party_type = str(getattr(line, "third_type", None) or "").lower()
    party_type = {"cliente": "customer", "proveedor": "supplier"}.get(party_type, party_type)
    party_id = str(getattr(line, "third_code", None) or "")
    ledger_type = "AR" if account_type in {"receivable", "customer_advance"} else "AP"
    source_signed = _journal_line_signed_amount(line, ledger_type)
    if not party_id or not party_type or source_signed == 0:
        return []
    currency = str(getattr(line, "currency_id", None) or document.transaction_currency or "")
    if not currency:
        raise ValueError(_("La línea AP/AR requiere moneda documental explícita."))
    economic_line_id = str(getattr(line, "economic_line_id", None) or line.id)
    reversal_source = None
    if getattr(document, "reversal_of", None):
        reversal_source = database.session.execute(
            select(ARAPLedgerEntry)
            .where(
                ARAPLedgerEntry.document_type == "journal_entry",
                ARAPLedgerEntry.document_id == str(document.reversal_of),
                ARAPLedgerEntry.economic_line_id == economic_line_id,
                ARAPLedgerEntry.is_reversal.is_(False),
            )
            .order_by(ARAPLedgerEntry.id)
            .limit(1)
        ).scalar_one_or_none()
    source = _new_movement(
        document,
        amount=source_signed,
        event_type="opening",
        options=MovementOptions(
            is_reversal=reversal_source is not None,
            reversal_of=str(reversal_source.id) if reversal_source is not None else None,
            ledger_type=ledger_type,
            party_type=party_type,
            party_id=party_id,
            currency=currency,
            document_type="journal_entry",
            document_id=reversal_source.document_id if reversal_source is not None else str(document.id),
            economic_line_id=economic_line_id,
            voucher_type="journal_entry",
            voucher_id=str(document.id),
        ),
    )
    movements = [source]
    direction = "debit" if source_signed > 0 else "credit"
    source_cache = _upsert_open_item_cache(
        movement=source,
        amount=abs(source_signed),
        direction=direction,
        account_id=str(account.id),
        economic_line_id=economic_line_id,
        unallocated_amount=Decimal("0") if reversal_source is not None else None,
    )
    if reversal_source is not None:
        _close_open_item_cache_for_movement(reversal_source)
    _populate_journal_line_books(document, entry_list, economic_line_id, ledger_type, source, reversal_source)
    allocation_movement = _process_journal_line_reference(
        document, line, party_type, party_id, str(account.id), currency, source, source_cache, source_signed
    )
    if allocation_movement:
        movements.append(allocation_movement)
    return movements


def post_journal_ar_ap(document: ComprobanteContable, entries: Iterable[GLEntry]) -> list[ARAPLedgerEntry]:
    """Publica líneas de tercero de un diario en el subledger AP/AR."""
    existing = (
        database.session.execute(
            select(ARAPLedgerEntry)
            .where(
                ARAPLedgerEntry.document_type == "journal_entry",
                ARAPLedgerEntry.voucher_type == "journal_entry",
                ARAPLedgerEntry.voucher_id == str(document.id),
            )
            .order_by(ARAPLedgerEntry.id)
        )
        .scalars()
        .all()
    )
    if existing:
        return list(existing)
    if document.reversal_of:
        originals = _cancellation_originals(
            document,
            {"journal_entry"},
            {str(document.reversal_of)},
            reference_id=str(document.reversal_of),
        )
        originals = sorted(originals, key=lambda row: 0 if row.event_type == "allocation" else 1)
        _lock_open_item_caches_for_movements(originals)
        return [_reverse_arap_movement(original, document, getattr(document, "date", None)) for original in originals]

    entry_list = list(entries)
    movements: list[ARAPLedgerEntry] = []
    for line in _journal_party_lines(document):
        movements.extend(_process_journal_party_line(document, line, entry_list))
    return movements


def _cancellation_originals(
    document: Any,
    source_types: set[str],
    source_ids: set[str],
    *,
    reference_id: str | None = None,
) -> list[ARAPLedgerEntry]:
    """Obtiene movimientos originales que deben tener una contrapartida."""
    already_reversed = select(ARAPLedgerEntry.reversal_of).where(
        ARAPLedgerEntry.is_reversal.is_(True),
        ARAPLedgerEntry.reversal_of.is_not(None),
    )
    include_reversal_movements = isinstance(document, ComprobanteContable)
    if isinstance(document, PaymentEntry):
        source_filter = (ARAPLedgerEntry.document_type == "payment_entry") & (
            ARAPLedgerEntry.document_id == str(document.id)
        ) | (ARAPLedgerEntry.reference_type == "payment_entry") & (ARAPLedgerEntry.reference_id == str(document.id))
    else:
        source_filter = (
            (ARAPLedgerEntry.document_type.in_(source_types)) & (ARAPLedgerEntry.document_id.in_(source_ids))
            | (ARAPLedgerEntry.voucher_type.in_(source_types)) & (ARAPLedgerEntry.voucher_id.in_(source_ids))
            | (ARAPLedgerEntry.reference_type == "journal_entry")
            & (ARAPLedgerEntry.reference_id == str(reference_id or document.id))
            | (ARAPLedgerEntry.voucher_type == "journal_entry") & (ARAPLedgerEntry.voucher_id == str(document.id))
        )
    query = (
        select(ARAPLedgerEntry)
        .where(source_filter, ~ARAPLedgerEntry.id.in_(already_reversed))
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if not include_reversal_movements:
        query = query.where(ARAPLedgerEntry.is_reversal.is_(False))
    originals = list(database.session.execute(query).scalars().all())
    if not originals:
        return originals

    original_ids = [str(movement.id) for movement in originals]
    book_entries = (
        database.session.execute(
            select(ARAPLedgerBookEntry).where(ARAPLedgerBookEntry.ledger_entry_id.in_(original_ids)).with_for_update()
        )
        .scalars()
        .all()
    )
    book_entries_by_movement: dict[str, list[ARAPLedgerBookEntry]] = {movement_id: [] for movement_id in original_ids}
    for book_entry in book_entries:
        book_entries_by_movement[str(book_entry.ledger_entry_id)].append(book_entry)
    for movement in originals:
        # A prior document lookup may have opened a snapshot before a concurrent
        # allocation committed. Locking reads above fetch current book evidence;
        # install it without marking rows dirty.
        set_committed_value(movement, "book_entries", book_entries_by_movement[str(movement.id)])
    return originals


def _reverse_arap_movement(
    original: ARAPLedgerEntry,
    document: Any,
    cancellation_date: date | None,
) -> ARAPLedgerEntry:
    """Crea una contrapartida y restaura el caché derivado de un movimiento."""
    reversal = ARAPLedgerEntry(
        company=original.company,
        ledger_type=original.ledger_type,
        party_type=original.party_type,
        party_id=original.party_id,
        document_type=original.document_type,
        document_id=original.document_id,
        document_no=original.document_no,
        posting_date=cancellation_date or getattr(document, "posting_date", None) or date.today(),
        document_date=original.document_date,
        event_type="cancellation",
        currency=original.currency,
        document_amount=-_decimal(original.document_amount),
        economic_line_id=original.economic_line_id,
        reference_type=original.reference_type,
        reference_id=original.reference_id,
        voucher_type=_document_type(document),
        voucher_id=str(document.id),
        is_reversal=True,
        reversal_of=original.id,
    )
    database.session.add(reversal)
    database.session.flush()
    for book_row in cast(list[ARAPLedgerBookEntry], original.book_entries):
        book = database.session.get(Book, book_row.ledger_id)
        if book:
            _add_book_entry(
                reversal,
                book=book,
                amount=-_decimal(book_row.book_amount),
                gl_entry=None,
                is_reversal=True,
                reversal_of=book_row,
                account_id=book_row.account_id,
                account_code=book_row.account_code,
            )
    cache = database.session.execute(
        select(ARAPOpenItem)
        .where(
            ARAPOpenItem.document_type == original.document_type,
            ARAPOpenItem.document_id == original.document_id,
            ARAPOpenItem.economic_line_id == (original.economic_line_id or original.document_id),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if cache is not None:
        if original.event_type == "opening":
            cache.unallocated_amount = Decimal("0")
        elif original.event_type == "allocation":
            cache.unallocated_amount = min(
                _decimal(cache.original_amount),
                _decimal(cache.unallocated_amount) + abs(_decimal(original.document_amount)),
            )
        cache.status = "open" if _decimal(cache.unallocated_amount) else "closed"
        cache.version = int(cache.version or 1) + 1
        database.session.add(cache)
    return reversal


def cancel_document_ar_ap(document: Any, *, cancellation_date: date | None = None) -> list[ARAPLedgerEntry]:
    """Agrega contrapartidas documentales para una anulación del mismo período."""
    source_types = {_document_type(document)}
    source_ids = {str(document.id)}
    if isinstance(document, ComprobanteContable):
        source_types.add("journal_entry")
    originals = _cancellation_originals(document, source_types, source_ids)
    originals = sorted(originals, key=lambda row: 0 if row.event_type == "allocation" else 1)
    _lock_open_item_caches_for_movements(originals)
    reversals = [_reverse_arap_movement(original, document, cancellation_date) for original in originals]
    if isinstance(document, PaymentEntry):
        _refresh_reversed_payment_targets(originals)
    if getattr(document, "is_monetary_adjustment", False):
        from cacao_accounting.database import ReconciliationItem

        items = database.session.scalars(
            select(ReconciliationItem).where(
                ReconciliationItem.source_type == _document_type(document),
                ReconciliationItem.source_id == str(document.id),
                ReconciliationItem.status.in_(("reconciled", "partial")),
            )
        ).all()
        for item in items:
            item.status = "cancelled"
    _refresh_reversal_document_caches(document)
    return reversals


def _refresh_reversed_payment_targets(originals: list[ARAPLedgerEntry]) -> None:
    """Actualiza las cachés de documentos afectados tras revertir aplicaciones."""
    from cacao_accounting.document_flow.payment import refresh_outstanding_amount_cache

    sales_document_types = {
        "sales_invoice",
        "sales_credit_note",
        "sales_debit_note",
        "sales_return",
        "sales_order",
    }
    purchase_document_types = {
        "purchase_invoice",
        "purchase_credit_note",
        "purchase_debit_note",
        "purchase_order",
    }
    document_ids = {
        (movement.document_type, movement.document_id)
        for movement in originals
        if movement.event_type == "allocation" and movement.document_type in sales_document_types | purchase_document_types
    }
    for document_type, document_id in document_ids:
        if document_type in sales_document_types:
            model = SalesOrder if document_type == "sales_order" else SalesInvoice
        else:
            model = PurchaseOrder if document_type == "purchase_order" else PurchaseInvoice
        target = database.session.get(model, document_id)
        if target is not None:
            refresh_outstanding_amount_cache(target)
