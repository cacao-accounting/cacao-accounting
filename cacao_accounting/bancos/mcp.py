"""Registro delegado de movimientos bancarios ya realizados, sin commit."""

from datetime import date
from decimal import Decimal, InvalidOperation

from cacao_accounting.i18n import _

from cacao_accounting.approval_policy import mcp_autoapproval_eligibility
from cacao_accounting.audit_trail_service import mcp_autoapproval_scope
from cacao_accounting.bancos.collection_service import _load_collection_account, create_payment
from cacao_accounting.bancos.services import currency_decimals
from cacao_accounting.database import PaymentEntry, User, database


def _details(kind: str, amount: str, party_id: str, invoice_id: str, target: str, offset: str) -> dict:
    """Deriva la dirección y las referencias sin aceptar asientos arbitrarios."""
    if kind in {"pay", "receive"} and party_id and not (target or offset):
        source = "purchase_invoice" if kind == "pay" else "sales_invoice"
        line = dict(reference_type=source, flow_source_type=source, reference_id=invoice_id, allocated_amount=amount)
        return dict(
            party_type="supplier" if kind == "pay" else "customer",
            party_id=party_id,
            lines=[line] if invoice_id else [],
            advance_mode=not invoice_id,
        )
    if kind == "internal_transfer" and target and not (party_id or invoice_id or offset):
        return {"target_bank_account_id": target}
    if kind in {"debit_note", "credit_note"} and offset and not (party_id or invoice_id or target):
        return {"paid_to_account_id" if kind == "debit_note" else "paid_from_account_id": offset}
    raise ValueError(_("Datos incompatibles con el movimiento bancario."))


def post_bank_operation(
    *,
    actor_id: str,
    company_id: str,
    kind: str,
    bank_account_id: str,
    posting_date: str,
    currency: str,
    amount: str,
    reference_no: str,
    party_id: str = "",
    invoice_id: str = "",
    target_bank_account_id: str = "",
    offset_account_id: str = "",
) -> PaymentEntry:
    """Valida la delegación y registra en la transacción MCP del llamador."""
    actor = database.session.get(User, actor_id, populate_existing=True)
    if not actor or not mcp_autoapproval_eligibility(actor, company_id):
        raise PermissionError(_("Delegación bancaria no autorizada."))
    details = _details(kind, amount, party_id, invoice_id, target_bank_account_id, offset_account_id)
    try:
        value = Decimal(amount)
    except InvalidOperation as exc:
        raise ValueError(_("Importe inválido.")) from exc
    exponent = value.as_tuple().exponent
    if not isinstance(exponent, int) or value <= 0 or exponent < -currency_decimals(currency):
        raise ValueError(_("Importe inválido."))
    if not reference_no.strip() or date.fromisoformat(posting_date).isoformat() != posting_date:
        raise ValueError(_("Referencia o fecha inválida."))
    if target_bank_account_id == bank_account_id:
        raise ValueError(_("Las cuentas deben ser distintas."))
    for account_id in sorted(filter(None, [bank_account_id, target_bank_account_id])):
        account = _load_collection_account(company_id, account_id)
        if account.account_kind != "bank" or account.currency != currency or account.gl_account_id == offset_account_id:
            raise ValueError(_("Cuenta bancaria o moneda inválida."))
    existing = database.session.execute(
        database.select(PaymentEntry.id)
        .filter_by(company=company_id, bank_account_id=bank_account_id, reference_no=reference_no.strip())
        .limit(1)
    ).first()
    if existing:
        raise ValueError(_("Referencia bancaria ya registrada."))
    payload = dict(
        company=company_id,
        payment_type=kind,
        bank_account_id=bank_account_id,
        posting_date=posting_date,
        currency=currency,
        paid_amount=amount,
        reference_no=reference_no.strip(),
        mode_of_payment="transfer",
        **details,
    )
    with mcp_autoapproval_scope():
        return create_payment(payload, actor_id=actor_id, authorization="cash", post=True)
