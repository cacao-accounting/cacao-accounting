# SPDX-License-Identifier: Apache-2.0
"""#1512: formularios y vistas financieras conservan la precision decimal."""

from __future__ import annotations

import json
import re
import subprocess
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from cacao_accounting.database import Party, SalesRequest, SalesRequestItem, database


def _run_node(script: str, *args: str) -> str:
    """Ejecuta JavaScript real y conserva el error detallado si falla."""
    module_args = [str(Path(arg).resolve()) for arg in args]
    result = subprocess.run(["node", "-e", script, *module_args], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def test_payment_to_currency_string_preserves_decimal_precision():
    html = Path("cacao_accounting/bancos/templates/bancos/pago_nuevo.html").read_text(encoding="utf-8")
    match = re.search(r"toCurrencyString:\s*function \(value\) \{.*?\n\s*\},", html, re.DOTALL)
    assert match, "toCurrencyString not found"
    fn = "const toCurrencyString = " + match.group(0).replace("toCurrencyString:", "").rstrip(",")

    node_script = (
        fn
        + "; console.log(toCurrencyString('9999999999999.9999'));"
        + " console.log(toCurrencyString('123456789012.3456'));"
        + " console.log(toCurrencyString('0012.3400'));"
        + " console.log(toCurrencyString('-0.0000'));"
    )
    result = subprocess.run(["node", "-e", node_script], capture_output=True, text=True, check=True)
    lines = result.stdout.strip().splitlines()
    assert lines == ["9999999999999.9999", "123456789012.3456", "12.34", "0"]


def test_payment_form_displays_large_amounts_without_binary_float():
    """Payment summaries, document balances, and tax rows format decimal text exactly."""
    template = Path("cacao_accounting/bancos/templates/bancos/pago_nuevo.html").read_text(encoding="utf-8")
    match = re.search(r"globalThis\.paymentEntryForm = function \(config\) \{.*?\n  \};", template, re.DOTALL)
    assert match, "paymentEntryForm not found"
    source = re.sub(r"\{\{.*?\}\}", "x", match.group(0), flags=re.DOTALL)
    script = (
        "globalThis.cacaoLocalIsoDate=()=> '2026-11-01';"
        "globalThis.cacaoDecimal=require(process.argv[2]);"
        "function cloneModalLine(line){return line ? {...line} : null;}" + source + """
const form=globalThis.paymentEntryForm({initial:{currency:'NIO',paid_amount:'9007199254740993.20'}});
process.stdout.write(JSON.stringify({
  summary:form.formatCurrency('9007199254740993.20'),
  document:form.formatDecimal('9007199254740993.20',2),
  tax:form.formatDecimal('9999999999999.9999',2)
}));
"""
    )
    result = json.loads(
        _run_node(script, "cacao_accounting/bancos/templates/bancos/pago_nuevo.html", "cacao_accounting/static/js/decimal.js")
    )

    assert result == {
        "summary": "NIO 9,007,199,254,740,993.20",
        "document": "9,007,199,254,740,993.20",
        "tax": "10,000,000,000,000.00",
    }
    assert "parseNumber(line.total_amount" not in template
    assert "Number(line.base_amount" not in template


def test_payment_alpine_payload_preserves_high_precision_amounts():
    """El flujo completo normaliza y serializa la asignación sin pasar por Number."""
    html = Path("cacao_accounting/bancos/templates/bancos/pago_nuevo.html").read_text(encoding="utf-8")
    match = re.search(r"globalThis\.paymentEntryForm = function \(config\) \{.*?\n  \};", html, re.DOTALL)
    assert match, "paymentEntryForm not found"
    source = re.sub(r"\{\{.*?\}\}", "x", match.group(0), flags=re.DOTALL)
    script = (
        "globalThis.cacaoLocalIsoDate=()=> '2026-11-01';"
        "function cloneModalLine(line){return line ? {...line} : null;}" + source + """
const form = globalThis.paymentEntryForm({initial: {
  company: 'cacao', currency: 'NIO', posting_date: '2026-11-01',
  paid_amount: '9999999999999.9999',
  lines: [{allocated_amount: '9999999999999.9999', outstanding_amount: '9999999999999.9999',
    discount_amount: '0', gain_loss_amount: '0', payment_exchange_rate: '1', currency: 'NIO'}]
}});
form.header.bank_account_id = 'BA-1';
form.prepareSubmit({preventDefault(){throw new Error('unexpected validation');}});
const payload = JSON.parse(form.payload);
console.log(JSON.stringify({paid: payload.paid_amount, allocated: payload.lines[0].allocated_amount,
  payment: payload.lines[0].payment_amount, integerSum: form.decimalAdd('1000', '0')}));
"""
    )
    result = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
    assert json.loads(result.stdout) == {
        "paid": "9999999999999.9999",
        "allocated": "9999999999999.9999",
        "payment": "9999999999999.9999",
        "integerSum": "1000",
    }


def test_transaction_form_calculates_and_serializes_line_without_binary_float():
    """El flujo Alpine conserva la entrada desde calcAmount hasta el payload."""
    js_path = Path("cacao_accounting/static/js/transaction-form.js")
    script = r"""
let alpineInit, factory;
global.document={getElementById:()=>null,querySelector:()=>null,addEventListener:(n,cb)=>{alpineInit=cb;}};
global.Alpine={data:(n,f)=>{factory=f;}};
global.bootstrap={Modal:{getOrCreateInstance:()=>({show(){},hide(){}})}};
require(process.argv[1]);
alpineInit();
const form=factory({formKey:'sales.order',items:[],uoms:[]});
const line={...form.newLine(), item_code:'ART-1', qty:'1', rate:'9999999999999.9999'};
form.lines=[line];
form.calcAmount(line);
const payload=form.mapLinesToPayload()[0];
process.stdout.write(JSON.stringify({qty:payload.qty,rate:payload.rate,amount:payload.amount,total:form.totalAmount}));
"""
    assert json.loads(_run_node(script, str(js_path))) == {
        "qty": "1",
        "rate": "9999999999999.9999",
        "amount": "9999999999999.9999",
        "total": "9999999999999.9999",
    }


def test_payment_tax_summary_recalculates_without_reference_error():
    """El resumen fiscal usa la variable separada y conserva todos los totales."""
    html = Path("cacao_accounting/bancos/templates/bancos/pago_nuevo.html").read_text(encoding="utf-8")
    match = re.search(r"globalThis\.paymentEntryForm = function \(config\) \{.*?\n  \};", html, re.DOTALL)
    assert match, "paymentEntryForm not found"
    source = re.sub(r"\{\{.*?\}\}", "x", match.group(0), flags=re.DOTALL)
    script = (
        "globalThis.cacaoLocalIsoDate=()=> '2026-11-01';"
        "function cloneModalLine(line){return line ? {...line} : null;}" + source + """
const form = globalThis.paymentEntryForm({initial: {
  company: 'cacao', currency: 'NIO', posting_date: '2026-11-01', paid_amount: '100',
  lines: [{allocated_amount: '100', payment_amount: '100', outstanding_amount: '100', discount_amount: '0',
    gain_loss_amount: '0', payment_exchange_rate: '1', currency: 'NIO'}]
}});
form.taxCharges.lines = [
  {type: 'tax', amount: '15', included_in_price: false, affects_document_total: true,
    accounting_treatment: 'expense'},
  {type: 'tax', amount: '5', included_in_price: false, affects_document_total: true,
    accounting_treatment: 'capitalizable_inventory_cost'},
  {type: 'tax', amount: '7', included_in_price: false, affects_document_total: true,
    accounting_treatment: 'separate_tax_account'},
  {type: 'withholding', amount: '3', included_in_price: false, affects_document_total: true,
    accounting_treatment: 'withholding'}
];
form.recalculateTaxSummary();
console.log(JSON.stringify(form.taxCharges.summary));
"""
    )
    result = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
    assert json.loads(result.stdout) == {
        "subtotal": "100",
        "document_tax_total": "27",
        "capitalizable_tax_total": "5",
        "separate_tax_total": "7",
        "withholding_total": "3",
        "grand_total": "127",
    }


def test_transaction_form_discount_uom_and_tax_use_exact_decimals():
    """Cantidad fraccionaria, descuento, UOM e impuesto conservan su escala real."""
    js_path = Path("cacao_accounting/static/js/transaction-form.js")
    script = r"""
let alpineInit, factory;
global.document={getElementById:()=>null,querySelector:()=>null,addEventListener:(n,cb)=>{alpineInit=cb;}};
global.Alpine={data:(n,f)=>{factory=f;}};
global.bootstrap={Modal:{getOrCreateInstance:()=>({show(){},hide(){}})}};
require(process.argv[1]); alpineInit();
const form=factory({formKey:'purchases.purchase_invoice',items:[],uoms:[]});
const discounted={...form.newLine(),qty:'1.5',rate:'123456789012.3456',discount_percentage:'2.5'};
form.calcAmount(discounted);
const converted={...form.newLine(),qty:'1.234567890',rate:'123456789012.3456',uom:'OLD',
  uom_factors:{OLD:'0.000000003',NEW:'0.000000001'}};
form.onUomChange(converted,'NEW');
form.lines=[{amount:'123456789012.3456'}];
const tax=form.normalizeTaxLine({manual:true,calculation_method:'percentage',base_amount:'123456789012.3456',
  rate:'7.25',amount:'0',type:'tax',accounting_treatment:'separate_tax_account',
  affects_document_total:true,included_in_price:false});
form.taxCharges.lines=[tax]; form.recalculateTaxSummary();
process.stdout.write(JSON.stringify({discounted:form._serializeLine(discounted).amount,
  converted:{qty:form._serializeLine(converted).qty,rate:form._serializeLine(converted).rate},
  tax:tax.amount,grand:form.taxCharges.summary.grand_total}));
"""
    assert json.loads(_run_node(script, str(js_path))) == {
        "discounted": "180555553930.5554",
        "converted": {"qty": "3.70370367", "rate": "41152263004.1152"},
        "tax": "8950617203.3951",
        "grand": "132407406215.7407",
    }


def test_document_flow_tree_renders_large_payment_balance_exactly():
    """El árbol no altera el total recibido ni el saldo aplicado calculado."""
    script = r"""
const {documentFlowTree,renderTree}=require(process.argv[1]);
const current={document_type:'payment_entry',total:'9007199254740993.20',unallocated_amount:'0.20',
  currency:'NIO',applied_amount:'9007199254740993.20'};
const tree=documentFlowTree({}); tree.current=current;
process.stdout.write(JSON.stringify({applied:tree.currentAppliedAmount,unallocated:tree.currentUnallocatedAmount,
  node:renderTree([current],current,true),summary:tree.renderCurrentNode()}));
"""
    result = json.loads(_run_node(script, "cacao_accounting/static/js/document-flow-tree.js"))
    assert result["applied"] == "9007199254740993"
    assert result["unallocated"] == "0.2"
    assert "NIO 9,007,199,254,740,993.20" in result["node"]
    assert "NIO 9,007,199,254,740,993.00" in result["summary"]
    assert "9,007,199,254,740,994" not in result["node"]


def test_dashboard_formats_large_financial_values_exactly():
    """KPI, tabla y existencia muestran los dígitos decimales del backend."""
    script = r"""
global.document={getElementById:()=>null,querySelector:()=>null};
require(process.argv[1]);
const dashboard=globalThis.dashboard();
process.stdout.write(JSON.stringify({money:dashboard.formatCurrency('9007199254740993.20','NIO'),
  quantity:dashboard.formatQuantity('12345678901.000000001'),
  table:dashboard.tableCells('sales',{name:'Cliente',total:'9007199254740993.20',currency:'NIO'})[1].value}));
"""
    result = json.loads(_run_node(script, "cacao_accounting/static/js/dashboard.js"))
    assert result["money"] == result["table"]
    assert "9,007,199,254,740,993.20" in result["money"]
    assert "9,007,199,254,740,994" not in result["money"]
    assert result["quantity"] == "12,345,678,901.000000001"


def test_backend_parses_maximum_decimal_text_without_rounding(app):
    """La frontera Python recibe exacto el mayor importe citado por el issue."""
    from cacao_accounting.ventas.services import _form_decimal

    with app.test_request_context("/", method="POST", data={"rate_0": "9999999999999.9999"}):
        assert _form_decimal("rate_0") == Decimal("9999999999999.9999")


def test_frontend_decimal_payload_persists_exactly_through_http(app, entorno_contable, authenticated_client):
    """El texto de Alpine sobrevive al POST y a la persistencia SQLite.

    SQLite almacena Numeric como REAL y no puede conservar el ejemplo máximo
    ``9999999999999.9999``; ese valor se verifica en la frontera Python. La
    integración usa el segundo valor discriminante del issue, sí representable.
    """
    js_path = Path("cacao_accounting/static/js/transaction-form.js")
    script = r"""
let alpineInit, factory;
global.document={getElementById:()=>null,querySelector:()=>null,addEventListener:(n,cb)=>{alpineInit=cb;}};
global.Alpine={data:(n,f)=>{factory=f;}};
global.bootstrap={Modal:{getOrCreateInstance:()=>({show(){},hide(){}})}};
require(process.argv[1]); alpineInit();
const form=factory({formKey:'sales.sales_request',items:[],uoms:[]});
const line={...form.newLine(),item_code:'ART01',qty:'1',rate:'123456789012.3456'};
form.lines=[line]; form.calcAmount(line);
process.stdout.write(JSON.stringify(form.mapLinesToPayload()[0]));
"""
    payload = json.loads(_run_node(script, str(js_path)))
    marcador = f"DEC-1512-{uuid4().hex[:10]}"
    with app.app_context():
        cliente_id = database.session.execute(database.select(Party).filter_by(code="CLI001")).scalar_one().id
    formulario = {
        "company": "cacao",
        "currency": "NIO",
        "posting_date": "2026-05-15",
        "customer_id": str(cliente_id),
        "remarks": marcador,
        "item_code_0": payload["item_code"],
        "item_name_0": "Artículo de precisión decimal",
        "qty_0": payload["qty"],
        "rate_0": payload["rate"],
        "amount_0": payload["amount"],
        "discount_percentage_0": payload["discount_percentage"],
        "discount_amount_0": payload["discount_amount"],
        "uom_0": "UND",
    }

    respuesta = authenticated_client().post("/sales/sales-request/new", data=formulario)

    assert respuesta.status_code == 302, respuesta.get_data(as_text=True)
    with app.app_context():
        pedido = database.session.execute(database.select(SalesRequest).filter_by(remarks=marcador)).scalar_one()
        linea = database.session.execute(database.select(SalesRequestItem).filter_by(sales_request_id=pedido.id)).scalar_one()
        assert Decimal(str(linea.qty)) == Decimal(payload["qty"]) == Decimal("1")
        assert Decimal(str(linea.rate)) == Decimal(payload["rate"]) == Decimal("123456789012.3456")
        assert Decimal(str(linea.amount)) == Decimal(payload["amount"]) == Decimal("123456789012.3456")
        assert Decimal(str(pedido.total)) == Decimal("123456789012.3456")


def test_shared_form_inputs_do_not_coerce_financial_values_to_number():
    """Los inputs del macro conservan texto decimal y cargan la utilidad común."""
    macros = Path("cacao_accounting/templates/macros.html").read_text(encoding="utf-8")
    template = Path("cacao_accounting/templates/transaction_form_macros.html").read_text(encoding="utf-8")
    assert macros.index("js/decimal.js") < macros.index("js/transaction-form.js")
    assert "x-model.number" not in template
    assert "Number(si.pending_qty" not in template
    assert "cacaoDecimal.isZero(line.qty)" in template
    assert "cacaoDecimal.formatFixed(si.pending_qty" in template
