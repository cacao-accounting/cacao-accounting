# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#1389: evita insertar dos veces las líneas importadas."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path


def _run_js(script: str) -> dict:
    js_path = Path(__file__).parents[1] / "cacao_accounting/static/js/transaction-form.js"
    result = subprocess.run(
        ["node", "-r", str(js_path.with_name("decimal.js")), "-e", script, str(js_path)],
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(result.stdout)


def test_insert_imported_lines_is_idempotent_1389():
    """Una segunda activación no debe duplicar líneas ya insertadas."""
    script = r"""
const fs=require('fs'),vm=require('vm');
const code=fs.readFileSync(process.argv[1],'utf8');
let alpineInit, factory;
global.document={getElementById:()=>null,addEventListener:(n,cb)=>{alpineInit=cb;}};
global.Alpine={data:(n,f)=>{factory=f;}};
global.bootstrap={Modal:{getOrCreateInstance:()=>({show(){},hide(){}})}};
eval(code); alpineInit();
const form=factory({formKey:'purchases.purchase_invoice', items:[], uoms:[]});
form.importModal.doctype='purchase_invoice';
form.importModal.schema={columns:[{key:'item_code'},{key:'quantity'},{key:'uom'},{key:'rate'}]};
form.importModal.parsedRows=[{item_code:'ITEM-1',quantity:'2',uom:'EA',rate:'10'}];
form.importModal.isValidated=true;
form.lines=[];
form.insertImportedLines();
form.insertImportedLines();
    const line=form.lines[0];
    process.stdout.write(JSON.stringify({
      lineCount: form.lines.length,
      qty: line.quantity ?? line.qty ?? line.cantidad ?? 0,
      isValidated: form.importModal.isValidated,
      parsedRows: form.importModal.parsedRows.length,
      isInserting: !!form.importModal.isInserting
    }));
"""
    out = _run_js(script)
    assert out["lineCount"] == 1
    assert float(out["qty"]) == 2.0
    assert out["isValidated"] is False
    assert out["parsedRows"] == 0
    assert out["isInserting"] is False
