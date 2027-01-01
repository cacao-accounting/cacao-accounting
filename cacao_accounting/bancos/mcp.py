"""Registro delegado de movimientos bancarios ya realizados, sin commit."""

from datetime import date
from decimal import Decimal, InvalidOperation

from cacao_accounting.approval_policy import mcp_autoapproval_eligibility
from cacao_accounting.audit_trail_service import mcp_autoapproval_scope
from cacao_accounting.bancos.collection_service import _load_collection_account, _load_collection_invoice, create_payment
from cacao_accounting.bancos.services import currency_decimals
from cacao_accounting.database import BankAccount, PaymentEntry, User, database
from cacao_accounting.i18n import _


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


def _amount(raw: str, currency: str) -> Decimal:
    """Valida importes positivos en la precisión de su moneda."""
    try:
        value = Decimal(raw)
    except InvalidOperation as exc:
        raise ValueError(_("Importe inválido.")) from exc
    exponent = value.as_tuple().exponent
    if not isinstance(exponent, int) or value <= 0 or exponent < -currency_decimals(currency):
        raise ValueError(_("Importe inválido."))
    return value


def _verify_destination(
    target: BankAccount, source_currency: str, amount: Decimal, day: date, target_currency: str, received_amount: str
) -> None:
    """Contrasta la confirmación con la conversión oficial del día."""
    from cacao_accounting.accounting_engine.settlement.engine import SettlementEngine
    from cacao_accounting.document_flow.payment import validate_payment_bank_account

    validate_payment_bank_account(company=target.company, bank_account_id=target.id, currency=target.currency)

    if not target_currency and not received_amount and target.currency == source_currency:
        return
    if not target_currency or target_currency != target.currency or not received_amount:
        raise ValueError(_("Indique moneda e importe de la cuenta de destino."))
    expected = SettlementEngine().transfer_received_amount(amount, source_currency, target_currency, day)
    if _amount(received_amount, target_currency) != expected:
        raise ValueError(_("El importe recibido no coincide con la conversión vigente."))


def _validate_method(kind: str, mode_of_payment: str, target_currency: str, received_amount: str) -> None:
    """Rechaza campos y medios que no corresponden al movimiento."""
    if mode_of_payment not in {"cash", "transfer"} or (mode_of_payment == "cash" and kind not in {"pay", "receive"}):
        raise ValueError(_("Medio de pago inválido."))
    if kind != "internal_transfer" and (target_currency or received_amount):
        raise ValueError(_("El destino solo corresponde a transferencias internas."))


def _deposit_groups(
    company: str, party_id: str, currency: str, total: Decimal, allocations: list[dict[str, str]]
) -> dict[str, list[dict[str, str]]]:
    """Bloquea cada factura una sola vez y agrupa el depósito por cliente."""
    if not 2 <= len(allocations) <= 100:
        raise ValueError(_("Indique entre dos y cien facturas."))
    amounts: dict[str, Decimal] = {}
    parties: dict[str, str] = {}
    for part in allocations:
        identifier = part["invoice_id"].strip()
        if not identifier or identifier in amounts:
            raise ValueError(_("Factura ausente o repetida."))
        owner = part.get("party_id", party_id)
        if not owner or owner == "MULTIPLE" or (party_id != "MULTIPLE" and owner != party_id):
            raise ValueError(_("Indique el cliente correcto en cada asignación."))
        parties[identifier] = owner
        amounts[identifier] = _amount(part["amount"], currency)
    if sum(amounts.values(), Decimal("0")) != total:
        raise ValueError(_("Las asignaciones no suman el depósito."))
    groups: dict[str, list[dict[str, str]]] = {}
    for identifier, allocated in sorted(amounts.items()):
        invoice = _load_collection_invoice(company, identifier)
        if invoice.customer_id != parties[identifier] or invoice.transaction_currency != currency:
            raise ValueError(_("La factura no pertenece al cliente o moneda del cobro."))
        groups.setdefault(parties[identifier], []).append(
            dict(
                reference_type="sales_invoice",
                flow_source_type="sales_invoice",
                reference_id=identifier,
                allocated_amount=str(allocated),
            )
        )
    return groups


def _post_deposit(
    payload: dict, allocations: list[dict[str, str]], value: Decimal, actor_id: str
) -> PaymentEntry | list[PaymentEntry]:
    """Genera comprobantes por cliente bajo la misma referencia y transacción."""
    groups = _deposit_groups(payload["company"], payload["party_id"], payload["currency"], value, allocations)
    payments = []
    with database.session.begin_nested():
        for party, lines in sorted(groups.items()):
            subtotal = sum((Decimal(line["allocated_amount"]) for line in lines), Decimal("0"))
            data = dict(payload, party_id=party, lines=lines, advance_mode=False, paid_amount=str(subtotal))
            payments.append(create_payment(data, actor_id=actor_id, authorization="cash", post=True))
    return payments[0] if len(payments) == 1 else payments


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
    mode_of_payment: str = "transfer",
    target_currency: str = "",
    received_amount: str = "",
    allocations: list[dict[str, str]] | None = None,
) -> PaymentEntry | list[PaymentEntry]:
    """Valida la delegación y registra en la transacción MCP del llamador."""
    actor = database.session.get(User, actor_id, populate_existing=True)
    if not actor or not mcp_autoapproval_eligibility(actor, company_id):
        raise PermissionError(_("Delegación bancaria no autorizada."))
    details = _details(kind, amount, party_id, invoice_id, target_bank_account_id, offset_account_id)
    value = _amount(amount, currency)
    _validate_method(kind, mode_of_payment, target_currency, received_amount)
    if not reference_no.strip() or date.fromisoformat(posting_date).isoformat() != posting_date:
        raise ValueError(_("Referencia o fecha inválida."))
    if target_bank_account_id == bank_account_id:
        raise ValueError(_("Las cuentas deben ser distintas."))
    for account_id in sorted(filter(None, [bank_account_id, target_bank_account_id])):
        account = _load_collection_account(company_id, account_id)
        expected_kind = "cash" if mode_of_payment == "cash" else "bank"
        if account.account_kind != expected_kind or account.gl_account_id == offset_account_id:
            raise ValueError(_("Cuenta bancaria o moneda inválida."))
        if account_id == target_bank_account_id:
            _verify_destination(account, currency, value, date.fromisoformat(posting_date), target_currency, received_amount)
        elif account.currency != currency:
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
        mode_of_payment=mode_of_payment,
        **details,
    )
    with mcp_autoapproval_scope():
        if allocations is not None:
            if kind != "receive" or invoice_id:
                raise ValueError(_("Las asignaciones requieren un cobro sin factura individual."))
            return _post_deposit(payload, allocations, value, actor_id)
        return create_payment(payload, actor_id=actor_id, authorization="cash", post=True)
