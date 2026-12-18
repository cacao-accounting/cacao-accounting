# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2678: bank statement previews display the readable account identity."""

from __future__ import annotations

import csv
import os
from uuid import uuid4

import pytest

from cacao_accounting.database import Bank, BankAccount, database
from cacao_accounting.imports.models import ImportBatch

DESKTOP = os.environ.get("CACAO_ACCOUNTING_DESKTOP", "").strip().lower() in {"1", "true", "yes", "on"}


@pytest.mark.skipif(DESKTOP, reason="El asistente de importación está deshabilitado en modo Desktop.")
def test_bank_statement_preview_shows_account_name_and_number(app, authenticated_client, tmp_path):
    """Render a bank account label without changing its source CSV identifier."""
    suffix = uuid4().hex[:8]
    with app.app_context():
        bank = Bank(name=f"Banco preview {suffix}")
        database.session.add(bank)
        database.session.flush()
        account = BankAccount(
            bank_id=bank.id,
            company="cacao",
            account_name=f"Caja Primaria {suffix}",
            account_no=f"2001-{suffix}",
            currency="NIO",
        )
        database.session.add(account)
        database.session.flush()

        source = tmp_path / "statement.csv"
        with source.open("w", encoding="utf-8", newline="") as csv_file:
            writer = csv.writer(csv_file)
            writer.writerow(["bank_account_id", "posting_date", "reference_number", "description", "deposit", "withdrawal"])
            writer.writerow([account.id, "2026-12-18", "REF-PREVIEW", "Apertura", "", "500"])

        batch = ImportBatch(
            company_id="cacao",
            record_type="bank_statement",
            source_format="csv",
            source_filename=source.name,
            source_path=str(source),
            import_status=1,
        )
        database.session.add(batch)
        database.session.commit()
        batch_id = batch.id
        account_id = account.id
        account_label = f"{account.account_name} - {account.account_no}"

    response = authenticated_client("admin").get(f"/imports/{batch_id}")

    assert response.status_code == 200
    preview_table = response.get_data(as_text=True).split("<tbody>", 1)[1].split("</tbody>", 1)[0]
    assert account_label in preview_table
    assert account_id not in preview_table
