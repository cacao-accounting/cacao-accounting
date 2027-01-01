# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2252/#2253: las herramientas documentales aplican el ACL por módulo.

El ámbito `documents.reports.read` autoriza la familia, pero no sustituye el
permiso del módulo dueño ni el acceso a la compañía del documento.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from cacao_accounting import create_app
from cacao_accounting.config import configuracion
from cacao_accounting.database import (
    ARAPLedgerEntry,
    BankAccount,
    Currency,
    DocumentRelation,
    Entity,
    Item,
    Modules,
    Party,
    PaymentEntry,
    PurchaseInvoice,
    PurchaseOrder,
    PurchaseReceipt,
    Roles,
    RolesAccess,
    RolesUser,
    SalesInvoice,
    SalesInvoiceItem,
    UOM,
    User,
    UserCompanyAccess,
    database,
)
from cacao_accounting.query_tools.context import QueryContext
from cacao_accounting.query_tools.document_acl import require_document_read
from cacao_accounting.query_tools.errors import ErrorCode, QueryToolError
from cacao_accounting.query_tools.handlers.documents import (
    get_document_details_handler,
    get_document_flow,
    get_document_lines_handler,
    get_document_status_handler,
)
from cacao_accounting.query_tools.handlers.operational import search_document_relations, search_payments


@pytest.fixture
def document_acl_scenario():
    """Create documents of three modules and one cross-module relation."""
    app = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "WTF_CSRF_ENABLED": False,
            "TESTING": True,
            "MODO_ESCRITORIO": False,
        }
    )
    suffix = uuid4().hex[:6]

    with app.app_context():
        database.create_all()
        database.session.add_all(
            [
                Currency(code="NIO", name="Córdoba", decimals=2, active=True, default=True),
                *[Modules(module=name, default=False, enabled=True) for name in ("sales", "purchases", "cash", "inventory")],
                Entity(
                    code="alpha",
                    name="Alfa",
                    company_name=f"Compañía Alfa {suffix}",
                    tax_id=f"TAX-A-{suffix}",
                    currency="NIO",
                    enabled=True,
                    status="default",
                ),
                Entity(
                    code="beta",
                    name="Beta",
                    company_name=f"Compañía Beta {suffix}",
                    tax_id=f"TAX-B-{suffix}",
                    currency="NIO",
                    enabled=True,
                ),
            ]
        )
        database.session.flush()
        database.session.add(UOM(code="UND", name="Unidad", is_active=True))
        database.session.flush()
        database.session.add(
            Item(
                code="ART-2252",
                name="Artículo consultado",
                item_type="goods",
                is_stock_item=False,
                default_uom="UND",
            )
        )
        database.session.flush()
        sale = SalesInvoice(
            company="alpha",
            posting_date=date(2026, 5, 10),
            docstatus=1,
            document_no=f"INV-{suffix}",
            document_type="sales_invoice",
            customer_name="Cliente",
            grand_total=100,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        purchase = PurchaseInvoice(
            company="alpha",
            posting_date=date(2026, 5, 10),
            docstatus=1,
            document_no=f"COM-{suffix}",
            document_type="purchase_invoice",
            supplier_name="Proveedor",
            grand_total=80,
        )
        payment = PaymentEntry(
            company="alpha",
            posting_date=date(2026, 5, 10),
            docstatus=1,
            document_no=f"PAY-{suffix}",
            payment_type="receive",
            party_type="customer",
            party_name="Cliente",
            paid_amount=100,
            currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add_all([sale, purchase, payment])
        database.session.flush()
        database.session.add(
            SalesInvoiceItem(
                sales_invoice_id=sale.id,
                item_code="ART-2252",
                item_name="Artículo consultado",
                qty=Decimal("2"),
                qty_in_base_uom=Decimal("2"),
                uom="UND",
                rate=Decimal("50"),
                amount=Decimal("100"),
                base_amount=Decimal("100"),
            )
        )
        database.session.flush()
        database.session.add(
            DocumentRelation(
                source_type="sales_invoice",
                source_id=sale.id,
                target_type="payment_entry",
                target_id=payment.id,
                company="alpha",
                qty=Decimal("1"),
                amount=Decimal("0"),
                relation_type="payment",
                status="active",
            )
        )
        database.session.commit()
        ids = {
            "sale": sale.id,
            "purchase": purchase.id,
            "payment": payment.id,
        }

    yield app, ids

    with app.app_context():
        database.session.remove()
        database.engine.dispose()


def _context(permissions: set[str], companies: list[str] | None = None) -> QueryContext:
    """Build a service-principal context with the requested scopes."""
    return QueryContext(
        user_id="service",
        company_ids=companies or ["alpha"],
        permissions=permissions,
        is_service_principal=True,
    )


def _denied(callable_) -> None:
    """Assert the call fails with a permission error."""
    with pytest.raises(QueryToolError) as excinfo:
        callable_()
    assert excinfo.value.code in {
        ErrorCode.PERMISSION_DENIED,
        ErrorCode.MODULE_DISABLED,
        ErrorCode.COMPANY_ACCESS_DENIED,
    }


def test_logistica_ve_flujo_sin_importes_comerciales(document_acl_scenario):
    """Inventario conserva trazabilidad sin revelar importes de compras."""
    app, _ids = document_acl_scenario
    with app.app_context():
        orden = PurchaseOrder(company="alpha", posting_date=date(2026, 5, 10), docstatus=1)
        recepcion = PurchaseReceipt(company="alpha", posting_date=date(2026, 5, 10), docstatus=1)
        orden.transaction_currency = recepcion.transaction_currency = "NIO"
        database.session.add_all([orden, recepcion])
        database.session.flush()
        database.session.add(
            DocumentRelation(
                source_type="purchase_order",
                source_id=orden.id,
                target_type="purchase_receipt",
                target_id=recepcion.id,
                company="alpha",
                qty=Decimal("2"),
                amount=Decimal("123.45"),
                relation_type="receipt",
                status="active",
            )
        )
        database.session.commit()
        inventario = _context({"documents.reports.read", "inventory.reports.read"})
        compras = _context({"documents.reports.read", "payables.reports.read"})
        for contexto, esperado in ((inventario, None), (compras, Decimal("123.45"))):
            flujo = get_document_flow.handler(
                context=contexto, company_id="alpha", document_type="purchase_order", document_id=orden.id
            )
            busqueda = search_document_relations.handler(context=contexto, company_id="alpha", document_id=orden.id)
            assert len(flujo["items"]) == len(busqueda["items"]) == 1
            for result in (flujo, busqueda):
                item = result["items"][0]
                assert item["amount_currency"] == (None if esperado is None else "NIO")
                assert item["amount_currency_status"] == ("redacted" if esperado is None else "resolved")
            if esperado is None:
                assert flujo["items"][0]["amount"] is None
                assert busqueda["items"][0]["amount"] is None
            else:
                assert Decimal(flujo["items"][0]["amount"]) == esperado
                assert Decimal(busqueda["items"][0]["amount"]) == esperado
            assert Decimal(flujo["items"][0]["qty"]) == 2

        usuario = User(user="logistica", name="Logística", password=b"unused", active=True)
        rol = Roles(name="logistica", note="Consulta inventario")
        database.session.add_all([usuario, rol])
        database.session.flush()
        modulo = database.session.execute(database.select(Modules).filter_by(module="inventory")).scalar_one()
        database.session.add_all(
            [
                RolesUser(user_id=usuario.id, role_id=rol.id, active=True),
                RolesAccess(rol_id=rol.id, module_id=modulo.id, access=True, view=True),
                UserCompanyAccess(user_id=usuario.id, company_code="alpha"),
            ]
        )
        database.session.commit()
        contexto_usuario = QueryContext(user_id=usuario.id, company_ids=["alpha"], permissions={"documents.reports.read"})
        resultado = get_document_flow.handler(
            context=contexto_usuario, company_id="alpha", document_type="purchase_order", document_id=orden.id
        )
        assert resultado["items"][0]["amount"] is None


def test_document_tools_require_the_owning_module(document_acl_scenario):
    """The company scope alone cannot read an invoice projection."""
    app, ids = document_acl_scenario
    context = _context({"documents.reports.read"})

    with app.app_context():
        _denied(
            lambda: get_document_details_handler.handler(
                context=context, company_id="alpha", document_type="sales_invoice", document_id=ids["sale"]
            )
        )
        _denied(
            lambda: get_document_status_handler.handler(
                context=context, company_id="alpha", document_type="purchase_invoice", document_id=ids["purchase"]
            )
        )


def test_document_lines_require_the_owning_module(document_acl_scenario):
    """El ámbito documents no sustituye el permiso del módulo para get_lines."""
    app, ids = document_acl_scenario
    context = _context({"documents.reports.read"})

    with app.app_context():
        _denied(
            lambda: get_document_lines_handler.handler(
                context=context, company_id="alpha", document_type="sales_invoice", document_id=ids["sale"]
            )
        )


def test_sales_scope_reads_lines_and_status(document_acl_scenario):
    """Las tres herramientas responden con el módulo dueño autorizado."""
    app, ids = document_acl_scenario
    context = _context({"documents.reports.read", "receivables.reports.read"})

    with app.app_context():
        lineas = get_document_lines_handler.handler(
            context=context, company_id="alpha", document_type="sales_invoice", document_id=ids["sale"]
        )
        estado = get_document_status_handler.handler(
            context=context, company_id="alpha", document_type="sales_invoice", document_id=ids["sale"]
        )
        detalle = get_document_details_handler.handler(
            context=context, company_id="alpha", document_type="sales_invoice", document_id=ids["sale"]
        )

        assert lineas["found"] is True
        assert len(lineas["items"]) == 1
        linea = lineas["items"][0]
        assert linea["item_code"] == "ART-2252"
        assert linea["item_name"] == "Artículo consultado"
        assert Decimal(linea["qty"]) == Decimal("2")
        assert linea["uom"] == "UND"
        assert Decimal(linea["rate"]) == Decimal("50")
        assert Decimal(linea["amount"]) == Decimal("100")
        assert lineas["page"]["total_items"] == 1
        assert estado["found"] is True
        assert detalle["found"] is True


def test_payment_details_report_currency_and_canonical_open_balance(document_acl_scenario):
    """Payment details expose the original amount and the AR/AP ledger balance."""
    app, ids = document_acl_scenario
    context = _context({"documents.reports.read", "banking.reports.read"})

    with app.app_context():
        database.session.add(Currency(code="USD", name="US Dollar", decimals=2, active=True, default=False))
        database.session.flush()
        party = Party(code="PAY-2846", name="Payment customer", is_customer=True)
        database.session.add(party)
        database.session.flush()
        payment = database.session.get(PaymentEntry, ids["payment"])
        assert payment is not None
        payment.party_id = party.id
        payment.party_type = "customer"
        payment.payment_type = "receive"
        payment.currency = "USD"
        payment.transaction_currency = "USD"
        payment.base_currency = "NIO"
        payment.exchange_rate = Decimal("35")
        payment.paid_amount = Decimal("0")
        payment.received_amount = Decimal("1000")
        payment.base_paid_amount = Decimal("0")
        payment.base_received_amount = Decimal("35000")
        database.session.add_all(
            [
                ARAPLedgerEntry(
                    company="alpha",
                    ledger_type="ar",
                    party_type="customer",
                    party_id=party.id,
                    document_type="payment_entry",
                    document_id=payment.id,
                    document_no=payment.document_no,
                    posting_date=date(2026, 5, 10),
                    event_type="opening",
                    currency="USD",
                    document_amount=Decimal("-1000"),
                ),
                ARAPLedgerEntry(
                    company="alpha",
                    ledger_type="ar",
                    party_type="customer",
                    party_id=party.id,
                    document_type="payment_entry",
                    document_id=payment.id,
                    document_no=payment.document_no,
                    posting_date=date(2026, 5, 10),
                    event_type="allocation",
                    currency="USD",
                    document_amount=Decimal("700"),
                ),
            ]
        )
        database.session.flush()

        response = get_document_details_handler.handler(
            context=context, company_id="alpha", document_type="payment_entry", document_id=payment.id
        )

        details = response["item"]
        assert response["provenance"]["completeness"]["complete"] is True
        assert details["currency"] == "USD"
        assert details["base_currency"] == "NIO"
        assert Decimal(details["exchange_rate"]) == Decimal("35")
        assert Decimal(details["grand_total"]) == Decimal("1000")
        assert Decimal(details["received_amount"]) == Decimal("1000")
        assert Decimal(details["base_amount"]) == Decimal("35000")
        assert Decimal(details["applied_amount"]) == Decimal("700")
        assert Decimal(details["outstanding_amount"]) == Decimal("300")
        assert Decimal(details["unallocated_amount"]) == Decimal("300")

        applied_payment = PaymentEntry(
            company="alpha",
            posting_date=date(2026, 5, 10),
            docstatus=1,
            document_no="PAY-2846-FULL",
            payment_type="receive",
            party_type="customer",
            party_id=party.id,
            currency="NIO",
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            paid_amount=Decimal("0"),
            received_amount=Decimal("700"),
            base_paid_amount=Decimal("0"),
            base_received_amount=Decimal("700"),
        )
        database.session.add(applied_payment)
        database.session.flush()
        database.session.add_all(
            [
                ARAPLedgerEntry(
                    company="alpha",
                    ledger_type="ar",
                    party_type="customer",
                    party_id=party.id,
                    document_type="payment_entry",
                    document_id=applied_payment.id,
                    document_no=applied_payment.document_no,
                    posting_date=date(2026, 5, 10),
                    event_type="opening",
                    currency="NIO",
                    document_amount=Decimal("-700"),
                ),
                ARAPLedgerEntry(
                    company="alpha",
                    ledger_type="ar",
                    party_type="customer",
                    party_id=party.id,
                    document_type="payment_entry",
                    document_id=applied_payment.id,
                    document_no=applied_payment.document_no,
                    posting_date=date(2026, 5, 10),
                    event_type="allocation",
                    currency="NIO",
                    document_amount=Decimal("700"),
                ),
            ]
        )
        database.session.flush()
        fully_applied = get_document_details_handler.handler(
            context=context, company_id="alpha", document_type="payment_entry", document_id=applied_payment.id
        )["item"]
        assert fully_applied["currency"] == "NIO"
        assert Decimal(fully_applied["grand_total"]) == Decimal("700")
        assert Decimal(fully_applied["applied_amount"]) == Decimal("700")
        assert Decimal(fully_applied["outstanding_amount"]) == Decimal("0")

        payment.docstatus = 2
        cancelled = get_document_details_handler.handler(
            context=context, company_id="alpha", document_type="payment_entry", document_id=payment.id
        )["item"]
        assert cancelled["status"] == "cancelled"
        assert Decimal(cancelled["grand_total"]) == Decimal("1000")
        assert Decimal(cancelled["applied_amount"]) == Decimal("0")
        assert Decimal(cancelled["outstanding_amount"]) == Decimal("0")


def test_internal_transfer_details_keep_source_and_target_currencies_separate(document_acl_scenario):
    """A transfer does not publish one total across its two bank currencies."""
    app, ids = document_acl_scenario
    context = _context({"documents.reports.read", "banking.reports.read"})

    with app.app_context():
        database.session.add(Currency(code="USD", name="US Dollar", decimals=2, active=True, default=False))
        database.session.flush()
        source = BankAccount(company="alpha", account_name="USD source", currency="USD")
        target = BankAccount(company="alpha", account_name="NIO target", currency="NIO")
        database.session.add_all([source, target])
        database.session.flush()
        payment = database.session.get(PaymentEntry, ids["payment"])
        assert payment is not None
        payment.payment_type = "internal_transfer"
        payment.bank_account_id = source.id
        payment.target_bank_account_id = target.id
        payment.currency = "USD"
        payment.transaction_currency = "USD"
        payment.base_currency = "NIO"
        payment.exchange_rate = Decimal("35")
        payment.paid_amount = Decimal("100")
        payment.received_amount = Decimal("3500")
        payment.base_paid_amount = Decimal("3500")
        payment.base_received_amount = None

        payments = search_payments.handler(
            context=_context({"banking.reports.read"}),
            company_id="alpha",
            payment_type="internal_transfer",
        )
        payment_row = next(item for item in payments["items"] if item["id"] == payment.id)
        assert payment_row["paid_amount_currency"] == "USD"
        assert payment_row["received_amount_currency"] == "NIO"
        assert payments["provenance"]["completeness"]["currency_resolved"] is True

        response = get_document_details_handler.handler(
            context=context, company_id="alpha", document_type="payment_entry", document_id=payment.id
        )

        details = response["item"]
        assert details["grand_total"] is None
        assert details["outstanding_amount"] is None
        assert details["source_currency"] == "USD"
        assert Decimal(details["source_amount"]) == Decimal("100")
        assert details["target_currency"] == "NIO"
        assert Decimal(details["target_amount"]) == Decimal("3500")
        assert details["base_received_amount"] is None

        payment.target_bank_account_id = None
        missing_target = get_document_details_handler.handler(
            context=context, company_id="alpha", document_type="payment_entry", document_id=payment.id
        )
        assert missing_target["item"]["target_currency"] is None
        assert missing_target["provenance"]["completeness"]["complete"] is False
        payment.target_bank_account_id = None
        payments_without_target = search_payments.handler(
            context=_context({"banking.reports.read"}),
            company_id="alpha",
            payment_type="internal_transfer",
        )
        assert payments_without_target["provenance"]["completeness"]["currency_resolved"] is False


def test_supplier_payment_details_use_paid_amount_and_functional_amount(document_acl_scenario):
    """Outgoing payments report paid amounts instead of a missing invoice total."""
    app, _ids = document_acl_scenario
    context = _context({"documents.reports.read", "banking.reports.read"})

    with app.app_context():
        database.session.add(Currency(code="USD", name="US Dollar", decimals=2, active=True, default=False))
        database.session.flush()
        supplier = Party(code="PAY-SUP-2846", name="Payment supplier", is_supplier=True)
        database.session.add(supplier)
        database.session.flush()
        payment = PaymentEntry(
            company="alpha",
            posting_date=date(2026, 5, 10),
            docstatus=1,
            document_no="PAY-SUP-2846",
            payment_type="pay",
            party_type="supplier",
            party_id=supplier.id,
            currency="USD",
            transaction_currency="USD",
            base_currency="NIO",
            exchange_rate=Decimal("35"),
            paid_amount=Decimal("20"),
            base_paid_amount=Decimal("700"),
            received_amount=Decimal("0"),
            base_received_amount=Decimal("0"),
        )
        database.session.add(payment)
        database.session.flush()

        details = get_document_details_handler.handler(
            context=context, company_id="alpha", document_type="payment_entry", document_id=payment.id
        )["item"]

        assert details["currency"] == "USD"
        assert Decimal(details["grand_total"]) == Decimal("20")
        assert Decimal(details["paid_amount"]) == Decimal("20")
        assert Decimal(details["base_amount"]) == Decimal("700")
        assert Decimal(details["unallocated_amount"]) == Decimal("20")
        assert Decimal(details["applied_amount"]) == Decimal("0")


def test_sales_scope_reads_sales_but_not_purchase(document_acl_scenario):
    """The sales module opens sales invoices and rejects purchases."""
    app, ids = document_acl_scenario
    context = _context({"documents.reports.read", "receivables.reports.read"})

    with app.app_context():
        sale = get_document_details_handler.handler(
            context=context, company_id="alpha", document_type="sales_invoice", document_id=ids["sale"]
        )
        assert sale["found"] is True
        _denied(
            lambda: get_document_details_handler.handler(
                context=context, company_id="alpha", document_type="purchase_invoice", document_id=ids["purchase"]
            )
        )


def test_flow_hides_relations_to_modules_without_permission(document_acl_scenario):
    """A sales reader does not see the linked cash payment in the flow."""
    app, ids = document_acl_scenario
    context = _context({"documents.reports.read", "receivables.reports.read"})

    with app.app_context():
        flow = get_document_flow.handler(
            context=context,
            company_id="alpha",
            document_type="sales_invoice",
            document_id=ids["sale"],
        )
        assert flow["items"] == []

        cash_context = _context({"documents.reports.read", "receivables.reports.read", "banking.reports.read"})
        visible = get_document_flow.handler(
            context=cash_context,
            company_id="alpha",
            document_type="sales_invoice",
            document_id=ids["sale"],
        )
        assert len(visible["items"]) == 1
        assert Decimal(visible["items"][0]["amount"]) == Decimal("0")
        assert visible["items"][0]["amount_currency_status"] == "resolved"
        assert visible["items"][0]["amount_currency"] == "NIO"

        if database.session.execute(database.select(Currency).filter_by(code="USD")).scalar_one_or_none() is None:
            database.session.add(Currency(code="USD", name="Dólar estadounidense", decimals=2, active=True))
            database.session.flush()
        payment = database.session.get(PaymentEntry, ids["payment"])
        assert payment is not None
        payment.currency = "USD"
        database.session.commit()
        ambiguous = get_document_flow.handler(
            context=cash_context,
            company_id="alpha",
            document_type="sales_invoice",
            document_id=ids["sale"],
        )
        assert ambiguous["items"][0]["source_currency"] == "NIO"
        assert ambiguous["items"][0]["target_currency"] == "USD"
        assert ambiguous["items"][0]["amount_currency"] is None
        assert ambiguous["items"][0]["amount_currency_status"] == "ambiguous"

        relation = database.session.execute(database.select(DocumentRelation).filter_by(source_id=ids["sale"])).scalar_one()
        relation.amount = None
        database.session.commit()
        missing_amount = get_document_flow.handler(
            context=cash_context,
            company_id="alpha",
            document_type="sales_invoice",
            document_id=ids["sale"],
        )
        assert missing_amount["items"][0]["amount"] is None


def test_search_relations_filters_by_readable_modules(document_acl_scenario):
    """A relation touching an unreadable module is excluded from the search."""
    app, ids = document_acl_scenario

    with app.app_context():
        sales_only = search_document_relations.handler(
            context=_context({"documents.reports.read", "receivables.reports.read"}),
            company_id="alpha",
        )
        assert sales_only["items"] == []

        with_cash = search_document_relations.handler(
            context=_context({"documents.reports.read", "receivables.reports.read", "banking.reports.read"}),
            company_id="alpha",
        )
        assert len(with_cash["items"]) == 1
        assert with_cash["items"][0]["target_id"] == ids["payment"]
        assert with_cash["items"][0]["amount_currency_status"] == "resolved"


def test_document_tools_enforce_company_scope(document_acl_scenario):
    """A scope for another company cannot read the document."""
    app, ids = document_acl_scenario
    context = _context({"documents.reports.read", "receivables.reports.read"}, companies=["beta"])

    with app.app_context():
        _denied(
            lambda: get_document_details_handler.handler(
                context=context, company_id="alpha", document_type="sales_invoice", document_id=ids["sale"]
            )
        )


def test_disabled_module_is_excluded_for_service_principals(document_acl_scenario):
    """Keeping the scope is not enough when the module is disabled."""
    app, _ids = document_acl_scenario
    context = _context({"documents.reports.read", "receivables.reports.read", "banking.reports.read"})

    with app.app_context():
        sales = database.session.execute(database.select(Modules).filter_by(module="sales")).scalar_one()
        sales.enabled = False
        database.session.commit()
        items = search_document_relations.handler(context=context, company_id="alpha")["items"]

    assert items == []


def test_real_service_scopes_open_sales_documents(document_acl_scenario):
    """The published scope vocabulary maps receivables to sales documents."""
    from cacao_accounting.query_tools.publication import permissions_for_scopes

    app, ids = document_acl_scenario
    context = _context(permissions_for_scopes({"documents.read", "receivables.read"}))

    with app.app_context():
        sale = get_document_details_handler.handler(
            context=context, company_id="alpha", document_type="sales_invoice", document_id=ids["sale"]
        )
        lines = get_document_lines_handler.handler(
            context=context, company_id="alpha", document_type="sales_invoice", document_id=ids["sale"]
        )

    assert sale["found"] is True
    assert sale["item"]["transaction_currency"] == "NIO"
    assert sale["item"]["base_currency"] == "NIO"
    assert lines["items"][0]["currency"] == "NIO"
    assert lines["items"][0]["base_currency"] == "NIO"
    assert sale["provenance"]["completeness"]["complete"] is True
    assert lines["provenance"]["completeness"]["complete"] is True


@pytest.mark.parametrize(
    ("purchases_enabled", "inventory_enabled", "permission"),
    [
        (True, False, "payables.reports.read"),
        (False, True, "inventory.reports.read"),
    ],
)
def test_purchase_receipt_acepta_cualquier_modulo_alternativo(
    document_acl_scenario, purchases_enabled, inventory_enabled, permission
):
    """Basta un módulo dueño habilitado y autorizado para leer la recepción."""
    app, _ids = document_acl_scenario
    context = _context({"documents.reports.read", permission})
    with app.app_context():
        for nombre, enabled in (("purchases", purchases_enabled), ("inventory", inventory_enabled)):
            modulo = database.session.execute(database.select(Modules).filter_by(module=nombre)).scalar_one()
            modulo.enabled = enabled
        database.session.commit()

        assert require_document_read(context, "purchase_receipt", "alpha") == ("purchases", "inventory")


def test_purchase_receipt_rechaza_si_ningun_alternativo_esta_habilitado(document_acl_scenario):
    """Sin ningún módulo dueño habilitado no hay lectura posible."""
    app, _ids = document_acl_scenario
    context = _context({"documents.reports.read", "payables.reports.read", "inventory.reports.read"})
    with app.app_context():
        for nombre in ("purchases", "inventory"):
            modulo = database.session.execute(database.select(Modules).filter_by(module=nombre)).scalar_one()
            modulo.enabled = False
        database.session.commit()

        with pytest.raises(QueryToolError) as excinfo:
            require_document_read(context, "purchase_receipt", "alpha")
        assert excinfo.value.code in {ErrorCode.MODULE_DISABLED, ErrorCode.PERMISSION_DENIED}
