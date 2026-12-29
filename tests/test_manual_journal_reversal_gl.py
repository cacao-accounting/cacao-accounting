# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Trazabilidad GL de reversas manuales (#1167, #1709)."""

from __future__ import annotations

from copy import deepcopy
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from cacao_accounting.contabilidad.journal_service import (
    JournalValidationError,
    create_journal_draft,
    duplicate_journal_as_reversal_draft,
    list_journal_lines,
    serialize_journal_for_form,
    submit_journal,
    update_journal_draft,
)
from cacao_accounting.contabilidad.posting_service import PostingError, post_comprobante_contable
from cacao_accounting.database import (
    AccountingPeriod,
    Book,
    ComprobanteContable,
    CostCenter,
    ExchangeRate,
    GLEntry,
    User,
    database,
)
from cacao_accounting.internal_control_service import audit_actor


def _prepare_multibook_reversal_inputs() -> None:
    """Set a distinct ledger currency and a new-period rate for the reversal."""
    database.session.add(CostCenter(code="MAIN", name="Principal", entity="cacao", active=True, enabled=True))
    database.session.add(CostCenter(code="ALT", name="Alternativo", entity="cacao", active=True, enabled=True))
    database.session.add(
        AccountingPeriod(
            entity="cacao",
            fiscal_year_id="FY2026",
            name="Junio 2026",
            start=date(2026, 6, 1),
            end=date(2026, 6, 30),
            enabled=True,
            is_closed=False,
            status="open",
        )
    )
    niif_book = database.session.execute(select(Book).where(Book.code == "NIIF")).scalar_one()
    niif_book.currency = "USD"
    database.session.add_all(
        [
            ExchangeRate(origin="USD", destination="NIO", rate=Decimal("37.50"), date=date(2026, 6, 1)),
            ExchangeRate(
                origin="NIO",
                destination="USD",
                rate=(Decimal("1") / Decimal("37.50")).quantize(Decimal("0.000000001")),
                date=date(2026, 6, 1),
            ),
        ]
    )
    database.session.commit()


def _post_source_journal(actor_id: str) -> str:
    """Post the three-line USD journal to the NIO and USD ledgers."""
    journal = create_journal_draft(
        {
            "company": "cacao",
            "posting_date": "2026-05-15",
            "books": ["DEFAULT_BOOK", "NIIF"],
            "transaction_currency": "USD",
            "base_currency": "NIO",
            "lines": [
                {
                    "order": 1,
                    "account": "5101",
                    "debit": "60",
                    "credit": "",
                    "cost_center": "MAIN",
                    "economic_line_id": "client-controlled-id",
                },
                {"order": 2, "account": "5101", "debit": "40", "credit": "", "cost_center": "MAIN"},
                {"order": 3, "account": "1101", "debit": "", "credit": "100"},
            ],
        },
        user_id=actor_id,
        assign_identifier=False,
    )
    submit_journal(journal.id, user_id=actor_id)
    return str(journal.id)


def _source_gl_by_economic_line(source_id: str) -> tuple[str, str, dict[tuple[str, str], GLEntry]]:
    """Check independently calculated source amounts per functional currency."""
    entries = (
        database.session.execute(
            select(GLEntry).where(
                GLEntry.voucher_type == "journal_entry",
                GLEntry.voucher_id == source_id,
                GLEntry.is_cancelled.is_(False),
            )
        )
        .scalars()
        .all()
    )
    primary_book_id = database.session.execute(select(Book.id).where(Book.code == "DEFAULT_BOOK")).scalar_one()
    niif_book_id = database.session.execute(select(Book.id).where(Book.code == "NIIF")).scalar_one()
    assert len(entries) == 6
    assert all(entry.economic_line_id != "client-controlled-id" for entry in entries)

    # DEFAULT_BOOK is NIO: 60/40/100 USD × 36.50 NIO/USD.
    # NIIF is USD: the transaction already uses the ledger currency.
    expected_source_rows = {
        primary_book_id: {
            ("5101", Decimal("2190.00"), Decimal("0.00")),
            ("5101", Decimal("1460.00"), Decimal("0.00")),
            ("1101", Decimal("0.00"), Decimal("3650.00")),
        },
        niif_book_id: {
            ("5101", Decimal("60.00"), Decimal("0.00")),
            ("5101", Decimal("40.00"), Decimal("0.00")),
            ("1101", Decimal("0.00"), Decimal("100.00")),
        },
    }
    for ledger_id, expected_rows in expected_source_rows.items():
        ledger_rows = {(entry.account_code, entry.debit, entry.credit) for entry in entries if entry.ledger_id == ledger_id}
        assert ledger_rows == expected_rows
        assert sum((debit for _account, debit, _credit in ledger_rows), Decimal("0")) == sum(
            (credit for _account, _debit, credit in ledger_rows), Decimal("0")
        )

    primary_source = next(entry for entry in entries if entry.ledger_id == primary_book_id)
    assert primary_source.exchange_rate == Decimal("36.50")
    by_line = {(entry.ledger_id, entry.economic_line_id): entry for entry in entries}
    assert len(by_line) == len(entries)
    return primary_book_id, niif_book_id, by_line


def _update_reversal_and_expect_rejection(reversal_id: str, actor_id: str, payload: dict, message: str) -> None:
    """Reject a changed source identity without persisting reversal GL."""
    reversal = update_journal_draft(reversal_id, payload, actor_id)
    with pytest.raises(JournalValidationError, match=message):
        submit_journal(reversal.id, user_id=actor_id)
    persisted = database.session.get(ComprobanteContable, reversal_id)
    gl_entry = database.session.execute(select(GLEntry.id).where(GLEntry.voucher_id == reversal_id)).scalar_one_or_none()
    assert persisted is not None and persisted.status == "draft"
    assert gl_entry is None


def _assert_invalid_reversal_edits(reversal_id: str, actor_id: str) -> ComprobanteContable:
    """Reject changes to amount, book, account, and accounting dimension."""
    valid_payload = serialize_journal_for_form(database.session.get(ComprobanteContable, reversal_id))
    cases = []
    amount_payload = deepcopy(valid_payload)
    amount_payload["lines"][0]["credit"] = "61"
    amount_payload["lines"][2]["debit"] = "101"
    cases.append((amount_payload, "no coincide con su línea GL de origen"))

    book_payload = deepcopy(valid_payload)
    for line in book_payload["lines"]:
        line["book"] = "DEFAULT_BOOK"
    cases.append((book_payload, "cada libro contable"))

    account_payload = deepcopy(valid_payload)
    account_payload["lines"][0]["account"] = "1101"
    cases.append((account_payload, "no coincide con su línea GL de origen"))

    dimension_payload = deepcopy(valid_payload)
    dimension_payload["lines"][0]["cost_center"] = "ALT"
    cases.append((dimension_payload, "no coincide con su línea GL de origen"))

    for payload, message in cases:
        _update_reversal_and_expect_rejection(reversal_id, actor_id, payload, message)
    return update_journal_draft(reversal_id, valid_payload, actor_id)


def _assert_posted_reversal_gl(
    reversal_id: str,
    primary_book_id: str,
    niif_book_id: str,
    source_by_line: dict[tuple[str, str], GLEntry],
) -> None:
    """Verify exact per-book inversions and immutable source-line amounts."""
    reversal_entries = (
        database.session.execute(
            select(GLEntry).where(
                GLEntry.voucher_type == "journal_entry",
                GLEntry.voucher_id == reversal_id,
                GLEntry.is_cancelled.is_(False),
            )
        )
        .scalars()
        .all()
    )
    assert len(reversal_entries) == len(source_by_line)
    assert all(entry.is_reversal for entry in reversal_entries)
    assert len({entry.reversal_of for entry in reversal_entries}) == len(source_by_line)

    expected_reversal_rows = {
        primary_book_id: {
            ("5101", Decimal("0.00"), Decimal("2190.00")),
            ("5101", Decimal("0.00"), Decimal("1460.00")),
            ("1101", Decimal("3650.00"), Decimal("0.00")),
        },
        niif_book_id: {
            ("5101", Decimal("0.00"), Decimal("60.00")),
            ("5101", Decimal("0.00"), Decimal("40.00")),
            ("1101", Decimal("100.00"), Decimal("0.00")),
        },
    }
    for ledger_id, expected_rows in expected_reversal_rows.items():
        ledger_entries = [entry for entry in reversal_entries if entry.ledger_id == ledger_id]
        ledger_rows = {(entry.account_code, entry.debit, entry.credit) for entry in ledger_entries}
        assert ledger_rows == expected_rows
        assert sum((entry.debit for entry in ledger_entries), Decimal("0")) == sum(
            (entry.credit for entry in ledger_entries), Decimal("0")
        )

    for entry in reversal_entries:
        source = source_by_line[(entry.ledger_id, entry.economic_line_id)]
        assert entry.reversal_of == source.id
        assert entry.account_id == source.account_id
        assert entry.debit == source.credit
        assert entry.credit == source.debit
        assert entry.exchange_rate == source.exchange_rate


def _assert_malformed_reversal_is_rejected(actor_id: str, source_id: str) -> None:
    """Reject orphaned economic-line identities without leaving GL evidence."""
    invalid_reversal = create_journal_draft(
        {
            "company": "cacao",
            "posting_date": "2026-06-20",
            "books": ["DEFAULT_BOOK", "NIIF"],
            "transaction_currency": "NIO",
            "lines": [
                {"order": 1, "account": "5101", "debit": "60", "credit": "", "cost_center": "MAIN"},
                {"order": 2, "account": "5101", "debit": "40", "credit": "", "cost_center": "MAIN"},
                {"order": 3, "account": "1101", "debit": "", "credit": "100"},
            ],
        },
        user_id=actor_id,
        assign_identifier=False,
    )
    invalid_reversal.reversal_of = source_id
    database.session.commit()
    with pytest.raises(JournalValidationError, match="no conserva su identidad contable de origen"):
        submit_journal(invalid_reversal.id, user_id=actor_id)

    for index, line in enumerate(list_journal_lines(invalid_reversal.id)):
        line.economic_line_id = f"missing-source-{index}"
    database.session.commit()
    with pytest.raises(JournalValidationError, match="línea GL de origen única"):
        submit_journal(invalid_reversal.id, user_id=actor_id)
    assert (
        database.session.execute(select(GLEntry.id).where(GLEntry.voucher_id == invalid_reversal.id)).scalar_one_or_none()
        is None
    )


@pytest.mark.usefixtures("entorno_contable")
def test_reversion_manual_enlaza_cada_linea_gl_de_origen(app):
    """La reversa multilibro conserva vínculo por línea, incluso con cuentas repetidas."""
    with app.app_context():
        actor_id = database.session.execute(select(User.id).where(User.user == "admin")).scalar_one()
        _prepare_multibook_reversal_inputs()
        source_id = _post_source_journal(actor_id)
        primary_book_id, niif_book_id, source_by_line = _source_gl_by_economic_line(source_id)
        reversal = duplicate_journal_as_reversal_draft(
            source_id,
            user_id=actor_id,
            reversal_date_raw=date(2026, 6, 15),
            reason="Corrección del registro original",
        )

        reversal = _assert_invalid_reversal_edits(str(reversal.id), actor_id)
        submit_journal(reversal.id, user_id=actor_id)
        _assert_posted_reversal_gl(str(reversal.id), primary_book_id, niif_book_id, source_by_line)
        with audit_actor(actor_id, "Administrador"):
            with pytest.raises(PostingError):
                post_comprobante_contable(reversal)
        _assert_malformed_reversal_is_rejected(actor_id, source_id)


@pytest.mark.usefixtures("entorno_contable")
def test_asiento_manual_sin_periodo_no_se_contabiliza(app):
    """A balanced journal outside configured periods remains a draft without GL rows."""
    with app.app_context():
        actor_id = database.session.execute(select(User.id).where(User.user == "admin")).scalar_one()
        if database.session.execute(select(CostCenter).filter_by(code="MAIN", entity="cacao")).scalar_one_or_none() is None:
            database.session.add(CostCenter(code="MAIN", name="Principal", entity="cacao", active=True, enabled=True))
            database.session.commit()
        journal = create_journal_draft(
            {
                "company": "cacao",
                "posting_date": "2027-01-15",
                "books": ["DEFAULT_BOOK"],
                "transaction_currency": "NIO",
                "lines": [
                    {"order": 1, "account": "5101", "debit": "100", "credit": "", "cost_center": "MAIN"},
                    {"order": 2, "account": "1101", "debit": "", "credit": "100"},
                ],
            },
            user_id=actor_id,
            assign_identifier=False,
        )

        with pytest.raises(JournalValidationError, match="No existe un periodo contable configurado"):
            submit_journal(journal.id, user_id=actor_id)

        database.session.refresh(journal)
        assert journal.status == "draft"
        assert (
            database.session.execute(select(GLEntry.id).where(GLEntry.voucher_id == journal.id)).scalar_one_or_none() is None
        )
