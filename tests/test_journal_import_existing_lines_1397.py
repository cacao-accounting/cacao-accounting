# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#1397: journal line import validates against the existing draft lines."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path


def _validate_journal_import(authenticated_client, imported_credit: str) -> dict:
    """Validate one credit line together with an existing 100 NIO debit."""
    response = authenticated_client("admin").post(
        "/api/line-import/validate",
        json={
            "doctype": "journal_entry",
            "context": {
                "company_id": "cacao",
                "posting_date": "2026-05-15",
                "books": ["DEFAULT_BOOK"],
                "transaction_currency": "NIO",
                "existing_lines": [{"account": "1101", "debit": "100", "currency": "NIO"}],
            },
            "rows": [{"account": "4101", "credit": imported_credit, "currency": "NIO"}],
        },
    )
    assert response.status_code == 200, response.get_data(as_text=True)
    return response.get_json()


def test_import_validation_balances_imported_lines_with_existing_draft(authenticated_client, entorno_contable):
    """An existing debit of 100 accepts the matching imported credit of 100."""
    del entorno_contable
    result = _validate_journal_import(authenticated_client, "100")

    assert result["valid"] is True
    assert result["errors"] == []
    assert len(result["rows"]) == 1
    assert result["rows"][0]["account"] == "4101"
    assert result["rows"][0]["credit"] == "100"


def test_import_validation_rejects_unbalanced_combined_journal(authenticated_client, entorno_contable):
    """An existing debit of 100 rejects an imported credit of only 50."""
    del entorno_contable
    result = _validate_journal_import(authenticated_client, "50")

    assert result["valid"] is False
    assert result["rows"] == []
    assert len(result["errors"]) == 1
    assert result["errors"][0]["field"] == "voucher"
    assert "balance" in result["errors"][0]["message"].lower()


def test_journal_import_snapshot_sends_existing_lines_to_validation():
    """The browser snapshot carries existing journal lines and new rows to the API."""
    js_path = Path(__file__).parents[1] / "cacao_accounting/static/js/transaction-form.js"
    script = r"""
const fs=require('fs'),vm=require('vm');
const code=fs.readFileSync(process.argv[1],'utf8');
let alpineInit,factory;
global.document={getElementById:()=>null,addEventListener:(n,cb)=>{alpineInit=cb;}};
global.Alpine={data:(n,f)=>{factory=f;}};
global.bootstrap={Modal:{getOrCreateInstance:()=>({show(){},hide(){}})}};
eval(code); alpineInit();
const form=factory({formKey:'accounting.journal',items:[],uoms:[]});
form.header={company:'cacao',currency:'NIO'};
form.importModal.doctype='journal_entry';
form.importModal.parsedRows=[{account:'4101',credit:'100',currency:'NIO'}];
form.lines=[{account:'1101',debit:'100',credit:'',currency:'NIO'}];
process.stdout.write(JSON.stringify(form.importValidationSnapshot()));
"""
    result = subprocess.run(
        ["node", "-r", str(js_path.with_name("decimal.js")), "-e", script, str(js_path)],
        check=True,
        capture_output=True,
        text=True,
    )
    snapshot = json.loads(result.stdout)

    assert snapshot["doctype"] == "journal_entry"
    assert snapshot["context"]["company_id"] == "cacao"
    assert snapshot["context"]["currency_id"] == "NIO"
    assert snapshot["context"]["existing_lines"] == [
        {
            "account": "1101",
            "debit": "100",
            "credit": "0",
            "currency": "NIO",
            "exchange_rate": "1",
            "party_type": "",
            "party": "",
            "cost_center": "",
            "project": "",
            "bank_account": "",
            "reference_type": "",
            "reference_name": "",
            "reference_open_item_id": "",
        }
    ]
    assert snapshot["rows"] == [{"account": "4101", "credit": "100", "currency": "NIO"}]
