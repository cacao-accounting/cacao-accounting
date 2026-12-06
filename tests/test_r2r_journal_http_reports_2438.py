# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2438: a posted journal is visible in R2R reports across active books."""

from __future__ import annotations

from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import select

from cacao_accounting.contabilidad.journal_service import (
    JOURNAL_STATUS_CANCELLED,
    JournalValidationError,
    cancel_submitted_journal,
    create_journal_draft,
    submit_journal,
)
from cacao_accounting.database import AccountingPeriod, Book, ComprobanteContable, GLEntry, User, database
from cacao_accounting.reportes.services import FinancialReportFilters, get_trial_balance_report


def _post_balanced_journal(app, reference: str) -> tuple[str, int, list[str], str]:
    """Post NIO 100 across the two active accounting books."""
    with app.app_context():
        actor = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        book_codes = database.session.scalars(
            select(Book.code).filter_by(entity="cacao", status="activo").order_by(Book.is_primary.desc(), Book.code)
        ).all()
        assert len(book_codes) >= 2
        journal = create_journal_draft(
            {
                "company": "cacao",
                "posting_date": "2026-05-15",
                "books": book_codes,
                "transaction_currency": "NIO",
                "base_currency": "NIO",
                "exchange_rate": "1",
                "reference": reference,
                "lines": [
                    {"account": "1102", "debit": "100", "credit": "0", "currency": "NIO"},
                    {"account": "4101", "debit": "0", "credit": "100", "currency": "NIO"},
                ],
            },
            user_id=actor.id,
        )
        submit_journal(journal.id, user_id=actor.id)
        database.session.commit()
        movements = database.session.scalars(select(GLEntry).filter_by(voucher_id=journal.id)).all()
        active_books = set(database.session.scalars(select(Book.id).filter_by(entity="cacao", status="activo")).all())
        assert len(movements) == len(active_books) * 2
        assert {movement.ledger_id for movement in movements} == active_books
        for ledger_id in active_books:
            book_rows = [movement for movement in movements if movement.ledger_id == ledger_id]
            assert sum((movement.debit for movement in book_rows), Decimal("0")) == Decimal("100")
            assert sum((movement.credit for movement in book_rows), Decimal("0")) == Decimal("100")
        return str(actor.id), actor.auth_version, book_codes, str(journal.id)


def _assert_trial_balance_route(client, app, ledger_code: str) -> None:
    """Check the HTTP report and its exact grouped balances for one ledger."""
    response = client.get(
        "/reports/trial-balance",
        query_string={
            "apply_filters": "1",
            "company": "cacao",
            "accounting_period": "P2026-05",
            "ledger": ledger_code,
        },
    )
    assert response.status_code == 200
    report_html = response.get_data(as_text=True)
    assert "Balanza de Comprobación" in report_html
    assert "1102" in report_html
    assert "4101" in report_html
    with app.app_context():
        report = get_trial_balance_report(
            FinancialReportFilters(company="cacao", ledger=ledger_code, accounting_period="P2026-05")
        )
    rows = {row.values["account_code"]: row.values for row in report.rows}
    assert rows["1102"]["debit"] == Decimal("100.0000")
    assert rows["4101"]["credit"] == Decimal("100.0000")
    assert report.totals["difference"] == Decimal("0.0000")


def _assert_closed_period_rejects_posting(app, actor_id: str, reference: str, book_codes: list[str]) -> None:
    """A closed period rejects a journal without writing GL evidence."""
    with app.app_context():
        period = database.session.get(AccountingPeriod, "P2026-05")
        assert period is not None
        period.is_closed = True
        database.session.commit()
        blocked = create_journal_draft(
            {
                "company": "cacao",
                "posting_date": "2026-05-20",
                "books": book_codes,
                "transaction_currency": "NIO",
                "base_currency": "NIO",
                "exchange_rate": "1",
                "reference": f"{reference}-CLOSED",
                "lines": [
                    {"account": "1102", "debit": "10", "credit": "0", "currency": "NIO"},
                    {"account": "4101", "debit": "0", "credit": "10", "currency": "NIO"},
                ],
            },
            user_id=actor_id,
        )
        database.session.commit()
        with pytest.raises(JournalValidationError):
            submit_journal(blocked.id, user_id=actor_id)
        database.session.rollback()
        assert database.session.scalars(select(GLEntry).filter_by(voucher_id=str(blocked.id))).all() == []


@pytest.mark.parametrize(
    ("environment_fixture", "desktop_mode"),
    [
        ("entorno_contable_sqlite_persistente", True),
        ("entorno_contable_sqlite_persistente", False),
        ("entorno_contable_postgresql", False),
    ],
    ids=["desktop-sqlite", "cloud-sqlite-diagnostic", "cloud-postgresql"],
)
def test_asiento_posteado_aparece_en_balanzas_http_y_cierre_bloquea_nuevo_asiento(request, environment_fixture, desktop_mode):
    """A journal updates every active book and a closed period rejects later posting atomically."""
    app = request.getfixturevalue(environment_fixture).app
    app.config["MODO_ESCRITORIO"] = desktop_mode
    app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    reference = f"R2R-2438-{uuid4().hex[:8]}"
    actor_id, auth_version, book_codes, _journal_id = _post_balanced_journal(app, reference)

    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = actor_id
        session["_auth_version"] = auth_version
        session["_fresh"] = True

    for ledger_code in book_codes:
        _assert_trial_balance_route(client, app, ledger_code)
    _assert_closed_period_rejects_posting(app, actor_id, reference, book_codes)


def test_anulacion_excluye_el_asiento_de_las_balanzas_sin_borrar_evidencia(entorno_contable_sqlite_persistente):
    """A cancelled journal keeps its GL rows but contributes nothing to R2R reports."""
    app = entorno_contable_sqlite_persistente.app
    app.config["MODO_ESCRITORIO"] = True
    app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    reference = f"R2R-CANCEL-{uuid4().hex[:8]}"
    actor_id, _auth_version, book_codes, journal_id = _post_balanced_journal(app, reference)

    with app.app_context():
        actor = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        evidence = database.session.scalars(select(GLEntry).filter_by(voucher_id=journal_id)).all()
        assert len(evidence) == len(book_codes) * 2
        cancel_submitted_journal(journal_id, user_id=actor.id, reason="Prueba de anulación R2R")
        database.session.commit()
        assert database.session.get(ComprobanteContable, journal_id).status == JOURNAL_STATUS_CANCELLED
        assert database.session.scalars(select(GLEntry).filter_by(voucher_id=journal_id)).all()

        for ledger_code in book_codes:
            report = get_trial_balance_report(
                FinancialReportFilters(company="cacao", ledger=ledger_code, accounting_period="P2026-05")
            )
            assert report.totals["difference"] == Decimal("0.0000")
            nonzero = [
                row
                for row in report.rows
                if row.values.get("debit") not in (None, Decimal("0.0000"))
                or row.values.get("credit") not in (None, Decimal("0.0000"))
            ]
            assert nonzero == []
