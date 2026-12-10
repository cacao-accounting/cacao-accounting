# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Caracteriza el posting público de notas bancarias (#2594)."""

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from flask_login import login_user
from sqlalchemy import delete, select

from cacao_accounting.approval_engine import approved_execution
from cacao_accounting.bancos.reconciliation_service import (
    BankReconciliationError,
    BankReconciliationMatch,
    BankReconciliationRequest,
    bank_transaction_pending_amount,
    find_bank_reconciliation_candidates,
    reconcile_bank_items,
)
from cacao_accounting.bancos.statement_service import auto_reconcile_bank_transaction
from cacao_accounting.imports.adapters.bank_statement import BankStatementAdapter
from cacao_accounting.contabilidad.posting_service import (
    PostingError,
    cancel_document,
    post_payment_entry,
    submit_document,
)
from cacao_accounting.database import (
    Accounts,
    ARAPLedgerEntry,
    ARAPOpenItem,
    Bank,
    BankAccount,
    BankMatchingRule,
    BankTransaction,
    Book,
    CompanyDefaultAccount,
    Currency,
    Entity,
    ExchangeRate,
    GLEntry,
    PaymentEntry,
    ReconciliationItem,
    User,
    database,
)
from cacao_accounting.internal_control_service import audit_actor
from cacao_accounting.numbers import quantize_money

FECHA = date(2026, 5, 15)


def test_tipo_de_pago_desconocido_se_rechaza_sin_contabilizar(entorno_contable_aislado):
    """An unsupported payment event cannot fall through to a legacy posting path."""
    with entorno_contable_aislado.app.app_context():
        note = PaymentEntry(company="cacao", payment_type="unknown", paid_amount=Decimal("1"), docstatus=1)
        actor = database.session.execute(select(User).filter_by(user="admin")).scalar_one()

        with audit_actor(actor.id, actor.name), approved_execution(note, actor.id):
            with pytest.raises(PostingError, match="no soportado"):
                post_payment_entry(note)


def _crear_cuenta(moneda: str, tipo: str, sufijo: str) -> str:
    """Crea una cuenta imputable para el escenario de nota bancaria."""
    account = Accounts(
        entity="cacao",
        code=f"NOTE-2594-{sufijo}",
        name=f"Cuenta {sufijo}",
        classification="asset" if tipo == "bank" else "expense" if tipo == "expense" else "revenue",
        account_type=tipo,
        currency=moneda,
        group=False,
        active=True,
        enabled=True,
    )
    database.session.add(account)
    database.session.flush()
    return str(account.id)


def _crear_nota(payment_type: str, bank_account_id: str, bank_gl_id: str, offset_id: str) -> PaymentEntry:
    """Construye un borrador de nota con las cuentas explícitas del escenario."""
    note = PaymentEntry(
        company="cacao",
        payment_type=payment_type,
        bank_account_id=bank_account_id,
        paid_from_account_id=offset_id if payment_type == "credit_note" else None,
        paid_to_account_id=offset_id if payment_type == "debit_note" else None,
        posting_date=FECHA,
        paid_amount=Decimal("125"),
        received_amount=Decimal("125"),
        currency="NIO",
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
        docstatus=0,
        document_no=f"NOTE-2594-{uuid4().hex[:8]}",
    )
    database.session.add(note)
    database.session.flush()
    assert database.session.get(BankAccount, bank_account_id).gl_account_id == bank_gl_id
    return note


def _post_note(note: PaymentEntry) -> list[GLEntry]:
    """Submit the note through its public posting entry point."""
    actor = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
    with audit_actor(actor.id, actor.name), approved_execution(note, actor.id):
        submit_document(note)
    return (
        database.session.execute(select(GLEntry).where(GLEntry.voucher_type == "payment_entry", GLEntry.voucher_id == note.id))
        .scalars()
        .all()
    )


def _set_currency_and_rate(code: str, decimals: int, destination: str, rate: str) -> None:
    """Prepare one real exchange-rate quote for the note posting scenario."""
    currency = database.session.execute(select(Currency).filter_by(code=code)).scalar_one_or_none()
    if currency is None:
        database.session.add(Currency(code=code, name=code, decimals=decimals, active=True, default=False))
    else:
        currency.decimals = decimals
    exchange = database.session.execute(
        select(ExchangeRate).filter_by(origin=code, destination=destination, date=FECHA)
    ).scalar_one_or_none()
    if exchange is None:
        database.session.add(ExchangeRate(origin=code, destination=destination, date=FECHA, rate=Decimal(rate)))
    else:
        exchange.rate = Decimal(rate)


@pytest.mark.parametrize(
    ("payment_type", "offset_type", "bank_side", "offset_side"),
    [
        ("debit_note", "expense", "credit", "debit"),
        ("credit_note", "income", "debit", "credit"),
    ],
)
def test_notas_bancarias_publican_ambas_cuentas_en_todos_los_libros(
    entorno_contable_aislado,
    payment_type,
    offset_type,
    bank_side,
    offset_side,
):
    """Each note type posts its bank and counterpart lines in every active book."""
    with entorno_contable_aislado.app.app_context():
        bank_gl_id = _crear_cuenta("NIO", "bank", uuid4().hex[:8])
        offset_id = _crear_cuenta("NIO", offset_type, uuid4().hex[:8])
        bank = Bank(name=f"Banco nota {uuid4().hex[:8]}", is_active=True)
        database.session.add(bank)
        database.session.flush()
        bank_account = BankAccount(
            bank_id=bank.id,
            company="cacao",
            account_name="Cuenta nota",
            account_no=f"NOTE-{uuid4().hex[:8]}",
            currency="NIO",
            gl_account_id=bank_gl_id,
            is_active=True,
        )
        database.session.add(bank_account)
        database.session.flush()
        note = _crear_nota(payment_type, str(bank_account.id), bank_gl_id, offset_id)

        rows = _post_note(note)
        active_books = database.session.execute(select(Book.id).filter_by(entity="cacao", status="activo")).scalars().all()

        assert len(rows) == 2 * len(active_books)
        assert database.session.execute(select(ARAPLedgerEntry.id).where(ARAPLedgerEntry.document_id == note.id)).all() == []
        assert database.session.execute(select(ARAPOpenItem.id).where(ARAPOpenItem.document_id == note.id)).all() == []
        for book_id in active_books:
            book_rows = [row for row in rows if row.ledger_id == book_id]
            assert len(book_rows) == 2
            assert {(row.account_id, row.debit, row.credit, row.bank_account_id) for row in book_rows} == {
                (
                    bank_gl_id,
                    Decimal("125.00") if bank_side == "debit" else Decimal("0.00"),
                    Decimal("125.00") if bank_side == "credit" else Decimal("0.00"),
                    str(bank_account.id),
                ),
                (
                    offset_id,
                    Decimal("125.00") if offset_side == "debit" else Decimal("0.00"),
                    Decimal("125.00") if offset_side == "credit" else Decimal("0.00"),
                    None,
                ),
            }


def _crear_cuenta_bancaria_para_nota(bank_gl_id: str) -> BankAccount:
    """Create the bank account used by a posted note and its statement row."""
    bank = Bank(name=f"Banco conciliación {uuid4().hex[:8]}", is_active=True)
    database.session.add(bank)
    database.session.flush()
    bank_account = BankAccount(
        bank_id=bank.id,
        company="cacao",
        account_name="Cuenta nota",
        account_no=f"NOTE-{uuid4().hex[:8]}",
        currency="NIO",
        gl_account_id=bank_gl_id,
        is_active=True,
    )
    database.session.add(bank_account)
    database.session.flush()
    return bank_account


def _crear_extracto_nota(
    note: PaymentEntry, statement_side: str, *, con_referencia: bool = True
) -> tuple[BankTransaction, BankMatchingRule, list[dict]]:
    """Import statement evidence and prepare a disabled automatic rule."""
    rule = BankMatchingRule(
        company="cacao",
        bank_account_id=note.bank_account_id,
        name=f"Conciliación automática {uuid4().hex[:8]}",
        days_tolerance=0,
        amount_tolerance=Decimal("0"),
        priority=1,
        is_active=True,
        auto_reconcile=False,
    )
    database.session.add(rule)
    database.session.commit()
    adapter = BankStatementAdapter()
    document = adapter.build_document(
        [
            {
                "bank_account_id": note.bank_account_id,
                "posting_date": FECHA,
                "reference_number": note.document_no if con_referencia else "",
                "description": "Extracto importado de nota bancaria",
                "deposit": Decimal("125") if statement_side == "deposit" else None,
                "withdrawal": Decimal("125") if statement_side == "withdrawal" else None,
            }
        ],
        {"company_id": "cacao", "import_fingerprint": f"note-{uuid4().hex}"},
    )
    adapter.persist_document(document)
    database.session.commit()
    transaction = database.session.execute(
        select(BankTransaction).filter_by(bank_account_id=note.bank_account_id)
    ).scalar_one()
    return transaction, rule, document


def _assert_note_candidate_and_get_gl_id(
    note: PaymentEntry, bank_gl_id: str, transaction: BankTransaction, gl_entries: list[GLEntry]
) -> str:
    """Assert statement matching offers the note once, not its bank GL mirror."""
    candidates = find_bank_reconciliation_candidates(transaction.id, days_tolerance=0, amount_tolerance=Decimal("0"))
    note_gl_ids = {entry.id for entry in gl_entries if entry.account_id == bank_gl_id}
    payment_candidates = [candidate for candidate in candidates if candidate.reference_id == note.id]
    mirrored_gl_candidates = [candidate for candidate in candidates if candidate.reference_id in note_gl_ids]
    assert len(payment_candidates) == 1
    assert payment_candidates[0].reference_type == "payment_entry"
    assert mirrored_gl_candidates == []
    primary_book = database.session.execute(select(Book).filter_by(entity="cacao", is_primary=True)).scalar_one()
    return next(entry.id for entry in gl_entries if entry.ledger_id == primary_book.id and entry.id in note_gl_ids)


def _reconcile_note_transaction(app, transaction: BankTransaction, rule: BankMatchingRule, gl_entry_id: str):
    """Reject direct GL matching, then reconcile the source payment document."""
    rule.auto_reconcile = True
    database.session.commit()
    actor = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
    with app.test_request_context("/"):
        login_user(actor)
        with pytest.raises(BankReconciliationError), database.session.begin_nested():
            reconcile_bank_items(
                BankReconciliationRequest(
                    company="cacao",
                    reconciliation_date=FECHA,
                    matches=[BankReconciliationMatch(transaction.id, "gl_entry", gl_entry_id, Decimal("125"))],
                ),
                actor_id=str(actor.id),
            )
        return auto_reconcile_bank_transaction(transaction.id, actor_id=str(actor.id))


@pytest.mark.parametrize(
    ("payment_type", "offset_type", "statement_side"),
    [("debit_note", "expense", "withdrawal"), ("credit_note", "income", "deposit")],
)
def test_extracto_de_nota_se_concilia_con_pago_y_no_con_su_espejo_gl(
    entorno_contable_aislado, payment_type, offset_type, statement_side
):
    """An imported statement row uses the posted note, not its duplicate GL projection."""
    with entorno_contable_aislado.app.app_context():
        bank_gl_id = _crear_cuenta("NIO", "bank", uuid4().hex[:8])
        offset_id = _crear_cuenta("NIO", offset_type, uuid4().hex[:8])
        bank_account = _crear_cuenta_bancaria_para_nota(bank_gl_id)
        note = _crear_nota(payment_type, str(bank_account.id), bank_gl_id, offset_id)
        gl_entries = _post_note(note)
        gl_count_before_import = database.session.execute(select(GLEntry.id)).all()
        transaction, rule, _document = _crear_extracto_nota(note, statement_side)
        assert database.session.execute(select(GLEntry.id)).all() == gl_count_before_import
        actor = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        with audit_actor(actor.id, actor.name), approved_execution(transaction, actor.id):
            with pytest.raises(PostingError, match="no soportado"):
                submit_document(transaction)
        database.session.expire_all()
        transaction = database.session.get(BankTransaction, transaction.id)
        assert transaction is not None
        assert database.session.execute(select(GLEntry.id)).all() == gl_count_before_import
        gl_entry_id = _assert_note_candidate_and_get_gl_id(note, bank_gl_id, transaction, gl_entries)
        result = _reconcile_note_transaction(entorno_contable_aislado.app, transaction, rule, gl_entry_id)

        assert result.reconciled is True
        assert result.candidate_reference_type == "payment_entry"
        assert result.candidate_reference_id == note.id
        assert database.session.get(BankTransaction, transaction.id).payment_entry_id == note.id


def test_reimportar_extracto_conciliado_conserva_una_sola_evidencia(entorno_contable_aislado):
    """Reimportar la misma fila ya conciliada no duplica movimiento ni partida."""
    with entorno_contable_aislado.app.app_context():
        bank_gl_id = _crear_cuenta("NIO", "bank", uuid4().hex[:8])
        offset_id = _crear_cuenta("NIO", "expense", uuid4().hex[:8])
        bank_account = _crear_cuenta_bancaria_para_nota(bank_gl_id)
        note = _crear_nota("debit_note", str(bank_account.id), bank_gl_id, offset_id)
        _post_note(note)
        transaction, rule, document = _crear_extracto_nota(note, "withdrawal")
        rule.auto_reconcile = True
        database.session.commit()
        actor = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        with entorno_contable_aislado.app.test_request_context("/"):
            login_user(actor)
            result = auto_reconcile_bank_transaction(transaction.id, actor_id=str(actor.id))
        database.session.commit()
        transaction_id = transaction.id
        partidas_iniciales = (
            database.session.execute(select(ReconciliationItem.id).where(ReconciliationItem.source_id == transaction_id))
            .scalars()
            .all()
        )
        pendiente_inicial = bank_transaction_pending_amount(database.session.get(BankTransaction, transaction_id))

        assert result.reconciled is True
        assert len(partidas_iniciales) == 1
        assert pendiente_inicial == Decimal("0")

        with pytest.raises(ValueError, match="ya existe en la base de datos"):
            BankStatementAdapter().persist_document(document)
        database.session.rollback()

        movimientos = (
            database.session.execute(select(BankTransaction).filter_by(bank_account_id=note.bank_account_id)).scalars().all()
        )
        partidas = (
            database.session.execute(select(ReconciliationItem).where(ReconciliationItem.source_id == transaction_id))
            .scalars()
            .all()
        )
        persistido = database.session.get(BankTransaction, transaction_id)

        assert len(movimientos) == 1
        assert len(partidas) == 1
        assert persistido is not None
        assert persistido.is_reconciled is True
        assert persistido.payment_entry_id == note.id
        assert bank_transaction_pending_amount(persistido) == Decimal("0")


def test_reimportar_extracto_sin_referencia_conciliado_se_omite(entorno_contable_aislado):
    """La identidad por huella descarta la repetición sin tocar la conciliación."""
    app = entorno_contable_aislado.app
    with app.app_context():
        bank_gl_id = _crear_cuenta("NIO", "bank", uuid4().hex[:8])
        offset_id = _crear_cuenta("NIO", "expense", uuid4().hex[:8])
        bank_account = _crear_cuenta_bancaria_para_nota(bank_gl_id)
        note = _crear_nota("debit_note", str(bank_account.id), bank_gl_id, offset_id)
        _post_note(note)
        transaction, rule, document = _crear_extracto_nota(note, "withdrawal", con_referencia=False)
        rule.auto_reconcile = True
        database.session.commit()
        actor = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        with app.test_request_context("/"):
            login_user(actor)
            result = auto_reconcile_bank_transaction(transaction.id, actor_id=str(actor.id))
        database.session.commit()
        transaction_id = transaction.id
        pendiente_antes = bank_transaction_pending_amount(database.session.get(BankTransaction, transaction_id))

        assert result.reconciled is True
        assert pendiente_antes == Decimal("0")

        BankStatementAdapter().persist_document(document)
        database.session.commit()

        movimientos = (
            database.session.execute(select(BankTransaction).filter_by(bank_account_id=note.bank_account_id)).scalars().all()
        )
        partidas = (
            database.session.execute(select(ReconciliationItem).where(ReconciliationItem.source_id == transaction_id))
            .scalars()
            .all()
        )
        persistido = database.session.get(BankTransaction, transaction_id)

        assert len(movimientos) == 1
        assert len(partidas) == 1
        assert persistido is not None
        assert persistido.is_reconciled is True
        assert persistido.payment_entry_id == note.id
        assert bank_transaction_pending_amount(persistido) == pendiente_antes


def test_extracto_conciliado_no_entra_al_flujo_de_anulacion(entorno_contable_aislado):
    """El movimiento importado es evidencia y no se anula como documento."""
    app = entorno_contable_aislado.app
    with app.app_context():
        bank_gl_id = _crear_cuenta("NIO", "bank", uuid4().hex[:8])
        offset_id = _crear_cuenta("NIO", "expense", uuid4().hex[:8])
        bank_account = _crear_cuenta_bancaria_para_nota(bank_gl_id)
        note = _crear_nota("debit_note", str(bank_account.id), bank_gl_id, offset_id)
        _post_note(note)
        transaction, rule, _document = _crear_extracto_nota(note, "withdrawal")
        rule.auto_reconcile = True
        database.session.commit()
        actor = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        with app.test_request_context("/"):
            login_user(actor)
            auto_reconcile_bank_transaction(transaction.id, actor_id=str(actor.id))
        database.session.commit()
        transaction_id, note_id = transaction.id, note.id

        movimiento = database.session.get(BankTransaction, transaction_id)
        with pytest.raises(PostingError) as exc_info:
            with audit_actor(actor.id, actor.name), approved_execution(movimiento, actor.id):
                cancel_document(
                    movimiento,
                    reason="Intento de anular evidencia de extracto",
                    actor_user_id=actor.id,
                    cancellation_date=FECHA,
                )
        database.session.rollback()

        movimiento = database.session.get(BankTransaction, transaction_id)
        partidas = (
            database.session.execute(select(ReconciliationItem).where(ReconciliationItem.source_id == transaction_id))
            .scalars()
            .all()
        )

        assert "Solo se puede cancelar un documento aprobado" in str(exc_info.value)
        assert movimiento is not None and movimiento.is_reconciled is True
        assert movimiento.payment_entry_id == note_id
        assert [partida.status for partida in partidas] == ["reconciled"]
        assert database.session.get(PaymentEntry, note_id).docstatus == 1


@pytest.mark.parametrize(("currency", "decimals"), [("X0", 0), ("X3", 3), ("X8", 8)])
def test_nota_debito_multimoneda_valora_cuenta_destino_y_redondeo_por_libro(
    entorno_contable_aislado,
    currency,
    decimals,
):
    """Cross-currency bank notes use target-account precision and book rounding."""
    with entorno_contable_aislado.app.app_context():
        books = database.session.execute(select(Book).filter_by(entity="cacao", status="activo")).scalars().all()
        source_rates = {"NIO": "40", "USD": "1.1"}
        target_rates = {"NIO": "36.7", "USD": "1"}
        for book in books:
            source_rate = "1" if book.currency == "EUR" else source_rates.get(book.currency, "2")
            target_rate = "1" if book.currency == currency else target_rates.get(book.currency, "2")
            _set_currency_and_rate("EUR", 2, str(book.currency), source_rate)
            if currency != book.currency:
                _set_currency_and_rate(currency, decimals, str(book.currency), target_rate)
        _set_currency_and_rate("EUR", 2, "EUR", "1")
        _set_currency_and_rate(currency, decimals, currency, "1")

        bank_gl_id = _crear_cuenta("EUR", "bank", uuid4().hex[:8])
        offset_id = _crear_cuenta(currency, "expense", uuid4().hex[:8])
        rounding_id = _crear_cuenta("NIO", "expense", uuid4().hex[:8])
        bank = Bank(name=f"Banco multimoneda {uuid4().hex[:8]}", is_active=True)
        database.session.add(bank)
        database.session.flush()
        bank_account = BankAccount(
            bank_id=bank.id,
            company="cacao",
            account_name="Cuenta EUR",
            account_no=f"NOTE-FX-{uuid4().hex[:8]}",
            currency="EUR",
            gl_account_id=bank_gl_id,
            is_active=True,
        )
        database.session.add(bank_account)
        database.session.flush()
        defaults = database.session.execute(select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
        defaults.default_rounding_account_id = rounding_id
        note = PaymentEntry(
            company="cacao",
            payment_type="debit_note",
            bank_account_id=str(bank_account.id),
            paid_to_account_id=offset_id,
            posting_date=FECHA,
            paid_amount=Decimal("100"),
            currency="EUR",
            transaction_currency="EUR",
            base_currency="NIO",
            exchange_rate=Decimal("40"),
            docstatus=0,
            document_no=f"NOTE-FX-{uuid4().hex[:8]}",
        )
        database.session.add(note)
        database.session.flush()

        rows = _post_note(note)
        source_rate_by_book = {"NIO": Decimal("40"), "USD": Decimal("1.1")}
        target_rate_by_book = {"NIO": Decimal("36.7"), "USD": Decimal("1")}
        for book in books:
            book_rows = [row for row in rows if row.ledger_id == book.id]
            assert sum((row.debit for row in book_rows), Decimal("0")) == sum((row.credit for row in book_rows), Decimal("0"))
            bank_rows = [row for row in book_rows if row.account_id == bank_gl_id]
            offset_rows = [row for row in book_rows if row.account_id == offset_id]
            assert len(bank_rows) == 1
            assert len(offset_rows) == 1
            assert bank_rows[0].bank_account_id == str(bank_account.id)
            assert bank_rows[0].account_currency == "EUR"
            assert offset_rows[0].account_currency == currency
            expected_offset = quantize_money(
                Decimal("100")
                * source_rate_by_book.get(book.currency, Decimal("2"))
                / target_rate_by_book.get(book.currency, Decimal("2")),
                decimals,
            )
            assert offset_rows[0].debit_in_account_currency == expected_offset
            assert all(row.account_id != rounding_id or row.account_currency == book.currency for row in book_rows), [
                (row.account_currency, row.debit, row.credit) for row in book_rows if row.account_id == rounding_id
            ]


def test_nota_debito_con_residuo_rechaza_sin_cuenta_de_redondeo(entorno_contable_aislado):
    """A destination-currency residue cannot post without its configured account."""
    with entorno_contable_aislado.app.app_context():
        book = database.session.execute(select(Book).filter_by(entity="cacao", is_primary=True)).scalar_one()
        if book.currency != "NIO":
            pytest.skip("El fixture requiere el libro funcional NIO para este escenario.")
        for active_book in database.session.execute(select(Book).filter_by(entity="cacao", status="activo")).scalars():
            source_rate = "40" if active_book.currency == "NIO" else "1.1"
            target_rate = "36.7" if active_book.currency == "NIO" else "1"
            _set_currency_and_rate("EUR", 2, str(active_book.currency), source_rate)
            _set_currency_and_rate("X0", 0, str(active_book.currency), target_rate)
        bank_gl_id = _crear_cuenta("EUR", "bank", uuid4().hex[:8])
        offset_id = _crear_cuenta("X0", "expense", uuid4().hex[:8])
        bank = Bank(name=f"Banco sin redondeo {uuid4().hex[:8]}", is_active=True)
        database.session.add(bank)
        database.session.flush()
        bank_account = BankAccount(
            bank_id=bank.id,
            company="cacao",
            account_name="Cuenta EUR",
            account_no=f"NOTE-NOROUND-{uuid4().hex[:8]}",
            currency="EUR",
            gl_account_id=bank_gl_id,
            is_active=True,
        )
        database.session.add(bank_account)
        database.session.flush()
        defaults = database.session.execute(select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
        defaults.default_rounding_account_id = None
        note = PaymentEntry(
            company="cacao",
            payment_type="debit_note",
            bank_account_id=str(bank_account.id),
            paid_to_account_id=offset_id,
            posting_date=FECHA,
            paid_amount=Decimal("100"),
            currency="EUR",
            transaction_currency="EUR",
            base_currency="NIO",
            exchange_rate=Decimal("40"),
            docstatus=0,
            document_no=f"NOTE-NOROUND-{uuid4().hex[:8]}",
        )
        database.session.add(note)
        database.session.flush()
        note_id = str(note.id)
        count_before = database.session.execute(select(GLEntry.id)).all()
        actor = database.session.execute(select(User).filter_by(user="admin")).scalar_one()

        with audit_actor(actor.id, actor.name), approved_execution(note, actor.id):
            with pytest.raises(PostingError, match="balance"):
                submit_document(note)
        assert database.session.get(PaymentEntry, note_id).docstatus == 0
        assert database.session.execute(select(GLEntry.id)).all() == count_before


def test_nota_bancaria_sin_tasa_funcional_rechaza_sin_efectos(entorno_contable_aislado):
    """A missing bank-to-book rate leaves both the note and all books untouched."""
    with entorno_contable_aislado.app.app_context():
        _set_currency_and_rate("EUR", 2, "NIO", "40")
        database.session.execute(delete(ExchangeRate).where(ExchangeRate.origin == "EUR", ExchangeRate.destination == "NIO"))
        bank_gl_id = _crear_cuenta("EUR", "bank", uuid4().hex[:8])
        offset_id = _crear_cuenta("EUR", "expense", uuid4().hex[:8])
        bank = Bank(name=f"Banco sin tasa {uuid4().hex[:8]}", is_active=True)
        database.session.add(bank)
        database.session.flush()
        bank_account = BankAccount(
            bank_id=bank.id,
            company="cacao",
            account_name="Cuenta EUR",
            account_no=f"NOTE-NORATE-{uuid4().hex[:8]}",
            currency="EUR",
            gl_account_id=bank_gl_id,
            is_active=True,
        )
        database.session.add(bank_account)
        database.session.flush()
        note = PaymentEntry(
            company="cacao",
            payment_type="debit_note",
            bank_account_id=str(bank_account.id),
            paid_to_account_id=offset_id,
            posting_date=FECHA,
            paid_amount=Decimal("100"),
            currency="EUR",
            transaction_currency="EUR",
            base_currency="NIO",
            exchange_rate=Decimal("40"),
            docstatus=0,
            document_no=f"NOTE-NORATE-{uuid4().hex[:8]}",
        )
        database.session.add(note)
        database.session.flush()
        note_id = str(note.id)
        count_before = database.session.execute(select(GLEntry.id)).all()
        actor = database.session.execute(select(User).filter_by(user="admin")).scalar_one()

        with audit_actor(actor.id, actor.name), approved_execution(note, actor.id):
            with pytest.raises(PostingError, match="tipo de cambio"):
                submit_document(note)

        assert database.session.get(PaymentEntry, note_id).docstatus == 0
        assert database.session.execute(select(GLEntry.id)).all() == count_before


@pytest.mark.parametrize(
    ("rounding_owner", "rounding_group", "message"),
    [("cacao", True, "utilizable"), ("otra", False, "pertenecer")],
)
def test_nota_debito_rechaza_cuenta_de_redondeo_invalida(
    entorno_contable_aislado,
    rounding_owner,
    rounding_group,
    message,
):
    """A residual cannot be posted to a grouped or foreign rounding account."""
    with entorno_contable_aislado.app.app_context():
        if rounding_owner == "otra":
            database.session.add(
                Entity(
                    code="otra",
                    name="Otra compañía",
                    company_name="Otra compañía SA",
                    tax_id=f"TAX-{uuid4().hex[:8]}",
                    currency="NIO",
                    enabled=True,
                )
            )
            database.session.flush()
        for book in database.session.execute(select(Book).filter_by(entity="cacao", status="activo")).scalars():
            source_rate = "40" if book.currency == "NIO" else "1.1"
            target_rate = "36.7" if book.currency == "NIO" else "1"
            _set_currency_and_rate("EUR", 2, str(book.currency), source_rate)
            _set_currency_and_rate("X0", 0, str(book.currency), target_rate)
        bank_gl_id = _crear_cuenta("EUR", "bank", uuid4().hex[:8])
        offset_id = _crear_cuenta("X0", "expense", uuid4().hex[:8])
        rounding = Accounts(
            entity=rounding_owner,
            code=f"NOTE-RND-{uuid4().hex[:8]}",
            name="Cuenta de redondeo inválida",
            classification="expense",
            account_type="expense",
            currency="NIO",
            active=True,
            enabled=True,
            group=rounding_group,
        )
        database.session.add(rounding)
        bank = Bank(name=f"Banco redondeo inválido {uuid4().hex[:8]}", is_active=True)
        database.session.add(bank)
        database.session.flush()
        bank_account = BankAccount(
            bank_id=bank.id,
            company="cacao",
            account_name="Cuenta EUR",
            account_no=f"NOTE-RND-{uuid4().hex[:8]}",
            currency="EUR",
            gl_account_id=bank_gl_id,
            is_active=True,
        )
        database.session.add(bank_account)
        database.session.flush()
        defaults = database.session.execute(select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
        defaults.default_rounding_account_id = str(rounding.id)
        note = PaymentEntry(
            company="cacao",
            payment_type="debit_note",
            bank_account_id=str(bank_account.id),
            paid_to_account_id=offset_id,
            posting_date=FECHA,
            paid_amount=Decimal("100"),
            currency="EUR",
            transaction_currency="EUR",
            base_currency="NIO",
            exchange_rate=Decimal("40"),
            docstatus=0,
            document_no=f"NOTE-BAD-RND-{uuid4().hex[:8]}",
        )
        database.session.add(note)
        database.session.flush()
        note_id = str(note.id)
        count_before = database.session.execute(select(GLEntry.id)).all()
        actor = database.session.execute(select(User).filter_by(user="admin")).scalar_one()

        with audit_actor(actor.id, actor.name), approved_execution(note, actor.id):
            with pytest.raises(PostingError, match=message):
                submit_document(note)

        assert database.session.get(PaymentEntry, note_id).docstatus == 0
        assert database.session.execute(select(GLEntry.id)).all() == count_before
