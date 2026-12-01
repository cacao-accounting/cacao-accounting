# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#1397: la prevalidación de importación considera líneas existentes del comprobante."""

from __future__ import annotations

from cacao_accounting.api.line_import import _validate_complete_journal_import


def test_journal_import_validation_balances_with_existing_lines(app, entorno_contable):
    """La validación combina filas existentes e importadas antes de balancear."""
    del entorno_contable
    errors: list[dict[str, object]] = []
    context = {
        "company_id": "cacao",
        "posting_date": "2026-05-15",
        "books": ["DEFAULT_BOOK"],
        "transaction_currency": "NIO",
        "exchange_rate": "",
        "existing_lines": [
            {"account": "1101", "debit": "100", "credit": "", "currency": "NIO"},
        ],
    }
    rows = [
        {"account": "4101", "debit": "", "credit": "100", "currency": "NIO"},
    ]

    with app.app_context():
        _validate_complete_journal_import(context, rows, "cacao", errors)

    assert errors == []


def test_journal_import_validation_rejects_when_combined_set_is_unbalanced(app, entorno_contable):
    """La prevalidación no debe aprobar filas importadas que desequilibran el comprobante."""
    del entorno_contable
    errors: list[dict[str, object]] = []
    context = {
        "company_id": "cacao",
        "posting_date": "2026-05-15",
        "books": ["DEFAULT_BOOK"],
        "transaction_currency": "NIO",
        "exchange_rate": "",
        "existing_lines": [
            {"account": "1101", "debit": "100", "credit": "", "currency": "NIO"},
        ],
    }
    rows = [
        {"account": "4101", "debit": "", "credit": "50", "currency": "NIO"},
    ]

    with app.app_context():
        _validate_complete_journal_import(context, rows, "cacao", errors)

    assert errors
    messages = [str(error.get("message", "")).lower() for error in errors]
    assert any("desbalance" in m or "balance" in m for m in messages), messages


def test_transaction_form_snapshot_includes_existing_journal_lines():
    """#1397: el frontend envía líneas existentes al validar importación de asiento."""
    js = open("cacao_accounting/static/js/transaction-form.js", encoding="utf-8").read()
    assert "existing_lines" in js
    assert "this.importModal.doctype === 'journal_entry'" in js
    assert "account: line.account || line.item_code || ''" in js
