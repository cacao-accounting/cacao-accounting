from __future__ import annotations

from contextlib import nullcontext
from decimal import Decimal
from hashlib import sha256
from types import SimpleNamespace

import pytest
from flask_login import login_user

from cacao_accounting.compras.services import (
    _required_mcp_text,
    _validate_mcp_invoice_line,
    _validate_mcp_receipt_line,
    create_purchase_invoice_draft_via_mcp,
    create_purchase_receipt_draft_via_mcp,
)
from cacao_accounting.approval_engine import ApprovalEngine
from cacao_accounting.database import AuditTrail, CacaoConfig, PurchaseInvoice, PurchaseReceipt, User, database


@pytest.fixture(autouse=True)
def _mcp_cloud_mode(request, monkeypatch):
    """Ejecuta en modo Cloud las pruebas del boundary MCP, exclusivo de Cloud."""
    if "app" in request.fixturenames:
        monkeypatch.setitem(request.getfixturevalue("app").config, "MODO_ESCRITORIO", False)
    if "entorno_contable_aislado" in request.fixturenames:
        monkeypatch.setitem(request.getfixturevalue("entorno_contable_aislado").app.config, "MODO_ESCRITORIO", False)


def test_mcp_linked_draft_uses_document_flow_and_is_audited(app, monkeypatch):
    from cacao_accounting.document_flow import mcp as mcp_flow

    target = SimpleNamespace(
        id="SQ-DRAFT-1",
        document_no="SQ-0001",
        company="cacao",
        docstatus=0,
        status="draft",
    )
    payload = {
        "company_id": "cacao",
        "target_document_type": "sales_quotation",
        "posting_date": "2026-12-15",
        "lines": [
            {
                "source_document_type": "sales_request",
                "source_document_id": "SR-APPROVED-1",
                "source_item_id": "SR-LINE-1",
                "qty": 2,
            }
        ],
    }
    with app.app_context():
        monkeypatch.setattr(mcp_flow, "current_user", SimpleNamespace(id="USER-1", is_authenticated=True, name="User"))
        monkeypatch.setattr(mcp_flow, "exige_acceso_compania", lambda *_args: None)
        monkeypatch.setattr(mcp_flow, "get_or_create_config_value", lambda _key, create: create())
        monkeypatch.setattr(mcp_flow, "set_config_value", lambda *_args: None)
        monkeypatch.setattr(mcp_flow, "log_task_event", lambda *_args: None)
        monkeypatch.setattr(mcp_flow, "audit_actor", lambda *_args: nullcontext())
        monkeypatch.setattr(mcp_flow.database.session, "get", lambda *_args: target)
        monkeypatch.setattr(mcp_flow.database.session, "commit", lambda: None)
        monkeypatch.setattr(
            mcp_flow,
            "create_target_document",
            lambda values, commit: {
                "target_type": values["target_document_type"],
                "target_id": "SQ-DRAFT-1",
                "document_no": "SQ-0001",
                "lines": [{"index": 0, "target_item_id": "SQ-LINE-1"}],
            },
        )

        result = mcp_flow.create_flow_draft_via_mcp(payload, idempotency_key="draft-1")

    assert result == {
        "id": "SQ-DRAFT-1",
        "document_no": "SQ-0001",
        "company_id": "cacao",
        "document_type": "sales_quotation",
        "docstatus": 0,
        "status": "draft",
        "source_lines": [{"index": 0, "target_item_id": "SQ-LINE-1"}],
    }


def test_mcp_linked_draft_rejects_money_and_unlisted_targets(app, monkeypatch):
    from cacao_accounting.document_flow import mcp as mcp_flow

    with app.app_context():
        monkeypatch.setattr(mcp_flow, "current_user", SimpleNamespace(id="USER-1", is_authenticated=True))
        with pytest.raises(ValueError, match="destino"):
            mcp_flow.create_flow_draft_via_mcp(
                {
                    "company_id": "cacao",
                    "target_document_type": "payment_entry",
                    "posting_date": "2026-12-15",
                    "lines": [{"source_type": "sales_invoice", "source_id": "INV-1", "source_item_id": "L-1", "qty": 1}],
                },
                idempotency_key="blocked-payment",
            )


def test_mcp_approval_request_uses_cacao_matrix_and_keeps_decision_outside_mcp(app, monkeypatch):
    from cacao_accounting import approval_engine
    from cacao_accounting.document_flow import mcp as mcp_flow

    user = SimpleNamespace(id="USER-1", name="Requester", is_authenticated=True)
    document = SimpleNamespace(id="DOC-1", company="cacao", docstatus=0)
    approval_request = SimpleNamespace(id="APR-1", status="Pending Approval")
    calls = []

    class FakeApprovalEngine:
        @staticmethod
        def is_enabled(company):
            assert company == "cacao"
            return True

        @staticmethod
        def request_approval(target, *, actor):
            assert target is document
            assert actor is user
            calls.append("request")
            return approval_request

    with app.app_context():
        monkeypatch.setattr(mcp_flow, "current_user", user)
        monkeypatch.setattr(
            mcp_flow, "get_document_type", lambda _: SimpleNamespace(module="sales", permission_module="sales")
        )
        monkeypatch.setattr(mcp_flow, "get_document_fresh", lambda *_: document)
        monkeypatch.setattr(mcp_flow, "document_matches_type", lambda *_: True)
        monkeypatch.setattr(mcp_flow, "exige_acceso_compania", lambda *args: calls.append(args))
        monkeypatch.setattr("cacao_accounting.document_flow.lock_document_flow_document", lambda *_: None)
        monkeypatch.setattr(approval_engine, "ApprovalEngine", FakeApprovalEngine)
        monkeypatch.setattr(mcp_flow, "audit_actor", lambda *_: nullcontext())
        monkeypatch.setattr(mcp_flow, "log_task_event", lambda *_: calls.append("audit"))
        monkeypatch.setattr(mcp_flow.database.session, "commit", lambda: calls.append("commit"))

        result = mcp_flow.request_document_approval_via_mcp(
            {"company_id": "cacao", "document_type": "sales_invoice", "document_id": "DOC-1"}
        )
        repeated = mcp_flow.request_document_approval_via_mcp(
            {"company_id": "cacao", "document_type": "sales_invoice", "document_id": "DOC-1"}
        )

    assert result == {
        "approval_request_id": "APR-1",
        "company_id": "cacao",
        "document_id": "DOC-1",
        "document_type": "sales_invoice",
        "status": "Pending Approval",
    }
    assert repeated == result
    assert calls[0] == ("sales", "cacao", "crear")
    assert calls.count("request") == 2
    assert "audit" in calls and "commit" in calls


def test_mcp_approval_request_rejects_submitted_document_without_calling_matrix(app, monkeypatch):
    from cacao_accounting.document_flow import mcp as mcp_flow

    with app.app_context():
        monkeypatch.setattr(mcp_flow, "current_user", SimpleNamespace(id="USER-1", is_authenticated=True, name="Requester"))
        monkeypatch.setattr(
            mcp_flow, "get_document_type", lambda _: SimpleNamespace(module="sales", permission_module="sales")
        )
        monkeypatch.setattr(mcp_flow, "get_document_fresh", lambda *_: SimpleNamespace(company="cacao", docstatus=1))
        monkeypatch.setattr(mcp_flow, "document_matches_type", lambda *_: True)
        monkeypatch.setattr(mcp_flow, "exige_acceso_compania", lambda *_: None)
        monkeypatch.setattr("cacao_accounting.document_flow.lock_document_flow_document", lambda *_: None)
        with pytest.raises(ValueError, match="borradores"):
            mcp_flow.request_document_approval_via_mcp(
                {"company_id": "cacao", "document_type": "sales_invoice", "document_id": "DOC-1"}
            )


def test_mcp_can_start_s2p_and_o2c_request_drafts_without_side_effects(entorno_contable_aislado):
    from cacao_accounting.database import (
        AccountingPeriod,
        ApprovalRequest,
        CompanyParty,
        GLEntry,
        Item,
        ItemPrice,
        Party,
        PriceList,
        PurchaseRequest,
        PurchaseRequestItem,
        SalesRequest,
        SalesRequestItem,
        StockBin,
    )
    from cacao_accounting.compras.services import create_purchase_request_draft_via_mcp
    from cacao_accounting.ventas.services import create_sales_request_draft_via_mcp

    app = entorno_contable_aislado.app
    with app.app_context():
        company = "cacao"
        period = database.session.execute(database.select(AccountingPeriod).filter_by(entity=company)).scalars().first()
        customer = database.session.execute(database.select(Party).filter_by(code="CLI001")).scalar_one()
        customer_link = database.session.execute(
            database.select(CompanyParty).filter_by(company=company, party_id=customer.id)
        ).scalar_one()
        item = database.session.execute(database.select(Item).filter_by(code="ART01")).scalar_one()
        item.is_purchase_item = True
        item.is_sale_item = True
        price_list = PriceList(
            name="MCP sales request test",
            company=company,
            currency="NIO",
            is_selling=True,
            is_buying=False,
            is_default=True,
            is_active=True,
        )
        database.session.add(price_list)
        database.session.flush()
        customer_link.default_price_list_id = price_list.id
        database.session.add(ItemPrice(item_code=item.code, price_list_id=price_list.id, uom="UND", price=Decimal("10")))
        database.session.commit()
        posting_date = period.start.isoformat()
        ledger_before = database.session.execute(database.select(GLEntry.id)).scalars().all()
        stock_before = database.session.execute(database.select(StockBin.id)).scalars().all()
        customer_id = customer.id

    purchase_payload = {
        "company_id": "cacao",
        "posting_date": posting_date,
        "transaction_currency": "NIO",
        "remarks": "Solicitud MCP",
        "lines": [{"item_code": "ART01", "qty": 3, "uom": "UND"}],
    }
    sales_payload = {
        "company_id": "cacao",
        "customer_id": customer_id,
        "posting_date": posting_date,
        "transaction_currency": "NIO",
        "remarks": "Pedido MCP",
        "lines": [{"item_code": "ART01", "qty": 2, "rate": 10, "uom": "UND"}],
    }
    with app.test_request_context("/"):
        admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        login_user(admin)
        purchase = create_purchase_request_draft_via_mcp(purchase_payload, idempotency_key="mcp-pr-start")
        purchase_retry = create_purchase_request_draft_via_mcp(purchase_payload, idempotency_key="mcp-pr-start")
        sales = create_sales_request_draft_via_mcp(sales_payload, idempotency_key="mcp-sr-start")
        sales_retry = create_sales_request_draft_via_mcp(sales_payload, idempotency_key="mcp-sr-start")

    assert purchase["docstatus"] == 0 and purchase_retry["id"] == purchase["id"]
    assert sales["docstatus"] == 0 and sales_retry["id"] == sales["id"]
    with app.app_context():
        purchase_doc = database.session.get(PurchaseRequest, purchase["id"])
        sales_doc = database.session.get(SalesRequest, sales["id"])
        assert purchase_doc is not None and purchase_doc.docstatus == 0
        assert sales_doc is not None and sales_doc.docstatus == 0
        assert (
            database.session.execute(
                database.select(ApprovalRequest).where(ApprovalRequest.document_id.in_([purchase_doc.id, sales_doc.id]))
            )
            .scalars()
            .all()
            == []
        )
        assert len(database.session.execute(database.select(PurchaseRequestItem)).scalars().all()) == 1
        assert len(database.session.execute(database.select(SalesRequestItem)).scalars().all()) == 1
        assert database.session.execute(database.select(GLEntry.id)).scalars().all() == ledger_before
        assert database.session.execute(database.select(StockBin.id)).scalars().all() == stock_before


def test_mcp_related_draft_creates_sales_quotation_from_approved_request(entorno_contable_aislado):
    from cacao_accounting.database import (
        AccountingPeriod,
        DocumentRelation,
        Party,
        SalesQuotation,
        SalesRequest,
        SalesRequestItem,
    )
    from cacao_accounting.document_flow.mcp import create_flow_draft_via_mcp

    app = entorno_contable_aislado.app
    with app.app_context():
        period = database.session.execute(database.select(AccountingPeriod).filter_by(entity="cacao")).scalars().first()
        customer = database.session.execute(database.select(Party).filter_by(code="CLI001")).scalar_one()
        assert period is not None
        posting_date = period.start.isoformat()
        request = SalesRequest(
            company="cacao",
            customer_id=customer.id,
            customer_name=customer.name,
            transaction_currency="NIO",
            base_currency="NIO",
            posting_date=period.start,
            docstatus=1,
            status="open",
        )
        database.session.add(request)
        database.session.flush()
        source_line = SalesRequestItem(
            sales_request_id=request.id,
            item_code="ART01",
            item_name="Artículo de prueba",
            qty=Decimal("4"),
            qty_in_base_uom=Decimal("4"),
            uom="UND",
            rate=Decimal("10"),
            amount=Decimal("40"),
        )
        database.session.add(source_line)
        database.session.commit()
        request_id, source_item_id = request.id, source_line.id

    payload = {
        "company_id": "cacao",
        "target_document_type": "sales_quotation",
        "posting_date": posting_date,
        "lines": [
            {
                "source_document_type": "sales_request",
                "source_document_id": request_id,
                "source_item_id": source_item_id,
                "qty": 2,
            }
        ],
    }
    with app.test_request_context("/"):
        admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        login_user(admin)
        result = create_flow_draft_via_mcp(payload, idempotency_key="sales-quotation-from-request")
        repeated = create_flow_draft_via_mcp(payload, idempotency_key="sales-quotation-from-request")

    assert result["document_type"] == "sales_quotation"
    assert result["docstatus"] == 0
    assert repeated["id"] == result["id"]
    with app.app_context():
        quotation = database.session.get(SalesQuotation, result["id"])
        assert quotation is not None and quotation.docstatus == 0
        created = database.session.execute(
            database.select(AuditTrail).filter_by(document_id=quotation.id, action="created")
        ).scalar_one()
        assert created.actor_user_id
        assert quotation.created_by == created.actor_user_id
        assert quotation.modified_by == created.actor_user_id
        mcp_event = database.session.execute(
            database.select(AuditTrail).filter_by(document_id=quotation.id, action="commented")
        ).scalar_one()
        assert mcp_event.comment is not None and "source=mcp" in mcp_event.comment
        relation = database.session.execute(
            database.select(DocumentRelation).filter_by(
                source_type="sales_request",
                source_id=request_id,
                source_item_id=source_item_id,
                target_type="sales_quotation",
                target_id=quotation.id,
                status="active",
            )
        ).scalar_one()
        assert relation.qty == Decimal("2")
        assert len(database.session.execute(database.select(SalesQuotation).filter_by(id=quotation.id)).scalars().all()) == 1


def _assert_mcp_created_audit(document) -> None:
    """Assert a created draft records its Cacao actor and MCP channel."""
    entry = database.session.execute(
        database.select(AuditTrail).filter_by(document_id=document.id, action="created")
    ).scalar_one()
    assert entry.actor_user_id
    assert document.created_by == entry.actor_user_id
    assert document.modified_by == entry.actor_user_id
    assert entry.comment is not None and "source=mcp" in entry.comment
    assert "idempotency_sha256=" in entry.comment


def test_mcp_invoice_line_maps_structured_values_to_existing_purchase_form_contract():
    values: dict[str, object] = {}

    _validate_mcp_invoice_line(
        {
            "item_code": "ITEM-1",
            "receipt_item_id": "RECEIPT-LINE-1",
            "qty": 2,
            "rate": 12.5,
            "description": "Invoice line",
            "uom": "EA",
        },
        0,
        "RECEIPT-1",
        values,
    )

    assert values == {
        "item_code_0": "ITEM-1",
        "qty_0": "2",
        "rate_0": "12.5",
        "uom_0": "EA",
        "description_0": "Invoice line",
        "source_type_0": "purchase_receipt",
        "source_id_0": "RECEIPT-1",
        "source_item_id_0": "RECEIPT-LINE-1",
    }
    assert Decimal(values["qty_0"]) * Decimal(values["rate_0"]) == Decimal("25.0")


def test_purchase_invoice_review_evidence_flags_invoice_quantity_above_receipt():
    from types import SimpleNamespace

    from cacao_accounting.compras.purchase_reconciliation_service import _purchase_invoice_review_line
    from cacao_accounting.database import DocumentRelation

    invoice_line = SimpleNamespace(
        id="INV-LINE-1",
        item_code="ITEM-1",
        item_name="Product",
        description="Product line",
        uom="EA",
        qty=Decimal("12"),
        qty_in_base_uom=Decimal("12"),
        rate=Decimal("10"),
        amount=Decimal("120"),
    )
    invoice_receipt_link = DocumentRelation(source_item_id="REC-LINE-1", qty=Decimal("10"), qty_in_base_uom=Decimal("10"))
    receipt_order_link = DocumentRelation(source_item_id="PO-LINE-1", qty=Decimal("10"), qty_in_base_uom=Decimal("10"))
    receipt_line = SimpleNamespace(
        id="REC-LINE-1",
        qty=Decimal("10"),
        qty_in_base_uom=Decimal("10"),
        rate=Decimal("10"),
        amount=Decimal("100"),
        uom="EA",
    )
    order_line = SimpleNamespace(
        id="PO-LINE-1",
        qty=Decimal("10"),
        qty_in_base_uom=Decimal("10"),
        rate=Decimal("10"),
        amount=Decimal("100"),
        uom="EA",
    )

    result = _purchase_invoice_review_line(
        invoice_line,
        {"INV-LINE-1": invoice_receipt_link},
        {"REC-LINE-1": receipt_order_link},
        {"REC-LINE-1": receipt_line},
        {"PO-LINE-1": order_line},
    )

    assert result["ordered_qty"] == "10"
    assert result["received_qty"] == "10"
    assert result["invoice_qty"] == "12"
    assert result["quantity_status"] == "difference"
    assert result["price_status"] == "match"
    assert result["order_price_status"] == "match"
    assert result["invoice_amount"] == "120"
    assert result["received_amount"] == "120"
    assert result["ordered_amount"] == "120"
    assert result["amount_status"] == "match"
    assert result["order_amount_status"] == "match"
    assert result["status"] == "difference"


def test_purchase_invoice_review_evidence_marks_absent_source_links_as_missing():
    from types import SimpleNamespace

    from cacao_accounting.compras.purchase_reconciliation_service import _purchase_invoice_review_line

    result = _purchase_invoice_review_line(
        SimpleNamespace(
            id="INV-LINE-1",
            item_code="ITEM-1",
            item_name=None,
            description=None,
            qty=Decimal("1"),
            qty_in_base_uom=None,
            rate=Decimal("10"),
            amount=Decimal("10"),
        ),
        {},
        {},
        {},
        {},
    )

    assert result["status"] == "missing"
    assert result["quantity_status"] == "missing"
    assert result["price_status"] == "missing"


@pytest.mark.parametrize("value", [None, "", "   ", 12, True])
def test_required_mcp_text_rejects_missing_or_non_text_values(value):
    with pytest.raises(ValueError):
        _required_mcp_text(value, "supplier_id", maximum=26)


def test_required_mcp_text_rejects_overlong_identifier():
    with pytest.raises(ValueError):
        _required_mcp_text("x" * 27, "supplier_id", maximum=26)


def test_mcp_invoice_rejecting_unmatched_order_rolls_back_idempotency_reservation(entorno_contable_aislado):
    app = entorno_contable_aislado.app
    payload = {
        "company_id": "cacao",
        "supplier_id": "SUPPLIER-MISSING",
        "supplier_invoice_no": "INV-MCP-1",
        "posting_date": "2026-12-15",
        "purchase_order_id": "ORDER-MISSING",
        "purchase_receipt_id": "RECEIPT-MISSING",
        "lines": [{"item_code": "ITEM-1", "receipt_item_id": "LINE-1", "qty": 1, "rate": 10}],
    }
    idempotency_key = "mcp-rejected-match"

    with app.test_request_context("/"):
        admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        login_user(admin)
        key_digest = sha256(f"{admin.id}\0cacao\0{idempotency_key}".encode()).hexdigest()[:41]
        config_key = f"mcp_i_{key_digest}"
        with pytest.raises(ValueError, match="deben existir y estar aprobadas"):
            create_purchase_invoice_draft_via_mcp(payload, idempotency_key=idempotency_key)

    assert database.session.execute(database.select(CacaoConfig).filter_by(key=config_key)).scalar_one_or_none() is None
    assert database.session.execute(database.select(PurchaseInvoice)).scalars().all() == []


def test_public_approval_snapshot_hash_matches_cacao_engine_snapshot(monkeypatch):
    monkeypatch.setattr(
        ApprovalEngine,
        "_approval_snapshot",
        classmethod(lambda cls, document: ({"id": document.id}, "canonical-hash")),
    )

    assert ApprovalEngine.approval_snapshot_hash(type("Document", (), {"id": "DOC-1"})()) == "canonical-hash"


def test_mcp_receipt_line_maps_order_item_and_warehouse_to_s2p_form(app, monkeypatch):
    order = type("PurchaseOrder", (), {"id": "PO-1"})()
    order_item = type(
        "PurchaseOrderItem",
        (),
        {
            "id": "PO-LINE-1",
            "purchase_order_id": "PO-1",
            "item_code": "ITEM-1",
            "item_name": "Item One",
            "uom": "EA",
            "description": "Order description",
        },
    )()
    values: dict[str, object] = {}
    with app.app_context():
        monkeypatch.setattr(database.session, "get", lambda model, item_id: order_item)
        _validate_mcp_receipt_line(
            {"purchase_order_item_id": "PO-LINE-1", "qty": 3, "warehouse": "WH-1"},
            0,
            order,
            values,
        )

    assert values["item_code_0"] == "ITEM-1"
    assert values["source_type_0"] == "purchase_order"
    assert values["source_id_0"] == "PO-1"
    assert values["source_item_id_0"] == "PO-LINE-1"
    assert values["warehouse_0"] == "WH-1"


def test_mcp_receipt_rejects_nonpositive_quantity(app, monkeypatch):
    order = type("PurchaseOrder", (), {"id": "PO-1"})()
    order_item = type(
        "PurchaseOrderItem",
        (),
        {
            "id": "PO-LINE-1",
            "purchase_order_id": "PO-1",
            "item_code": "ITEM-1",
            "item_name": "Item One",
            "uom": "EA",
            "description": "Order description",
        },
    )()
    with app.app_context():
        monkeypatch.setattr(database.session, "get", lambda model, item_id: order_item)
        with pytest.raises(ValueError, match="mayor que cero"):
            _validate_mcp_receipt_line(
                {"purchase_order_item_id": "PO-LINE-1", "qty": 0, "warehouse": "WH-1"},
                0,
                order,
                {},
            )


def test_mcp_receipt_rejecting_missing_order_rolls_back_idempotency_reservation(entorno_contable_aislado):
    app = entorno_contable_aislado.app
    payload = {
        "company_id": "cacao",
        "purchase_order_id": "ORDER-MISSING",
        "posting_date": "2026-12-15",
        "lines": [{"purchase_order_item_id": "PO-LINE-MISSING", "qty": 1, "warehouse": "WH-1"}],
    }
    idempotency_key = "mcp-rejected-receipt"

    with app.test_request_context("/"):
        admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        login_user(admin)
        key_digest = sha256(f"{admin.id}\0cacao\0{idempotency_key}".encode()).hexdigest()[:40]
        config_key = f"mcp_r_i_{key_digest}"
        with pytest.raises(ValueError, match="orden de compra debe existir"):
            create_purchase_receipt_draft_via_mcp(payload, idempotency_key=idempotency_key)

    assert database.session.execute(database.select(CacaoConfig).filter_by(key=config_key)).scalar_one_or_none() is None
    assert database.session.execute(database.select(PurchaseReceipt)).scalars().all() == []


def test_mcp_delivery_line_maps_approved_order_item_and_warehouse(app, monkeypatch):
    from cacao_accounting.ventas.services import _validate_mcp_delivery_line

    order = type("SalesOrder", (), {"id": "SO-1"})()
    order_item = type(
        "SalesOrderItem",
        (),
        {
            "id": "SO-LINE-1",
            "sales_order_id": "SO-1",
            "item_code": "ITEM-1",
            "item_name": "Item One",
            "uom": "EA",
            "warehouse": "WH-1",
            "description": "Order description",
        },
    )()
    values: dict[str, object] = {}
    with app.app_context():
        monkeypatch.setattr(database.session, "get", lambda model, item_id: order_item)
        _validate_mcp_delivery_line(
            {"sales_order_item_id": "SO-LINE-1", "qty": 2},
            0,
            order,
            values,
        )

    assert values["item_code_0"] == "ITEM-1"
    assert values["source_type_0"] == "sales_order"
    assert values["source_id_0"] == "SO-1"
    assert values["source_item_id_0"] == "SO-LINE-1"
    assert values["warehouse_0"] == "WH-1"


def test_mcp_delivery_line_rejects_an_order_line_from_another_order(app, monkeypatch):
    from cacao_accounting.ventas.services import _validate_mcp_delivery_line

    order = type("SalesOrder", (), {"id": "SO-1"})()
    order_item = type("SalesOrderItem", (), {"id": "SO-LINE-2", "sales_order_id": "SO-2"})()
    with app.app_context():
        monkeypatch.setattr(database.session, "get", lambda model, item_id: order_item)
        with pytest.raises(ValueError, match="no pertenece a la orden de venta"):
            _validate_mcp_delivery_line(
                {"sales_order_item_id": "SO-LINE-2", "qty": 2, "warehouse": "WH-1"},
                0,
                order,
                {},
            )


@pytest.mark.parametrize("quantity", [0, -1, True, "NaN", "Infinity", "not-a-number"])
def test_mcp_delivery_line_rejects_nonpositive_or_nonfinite_quantity(app, monkeypatch, quantity):
    from cacao_accounting.ventas.services import _validate_mcp_delivery_line

    order = type("SalesOrder", (), {"id": "SO-1"})()
    order_item = type(
        "SalesOrderItem",
        (),
        {"id": "SO-LINE-1", "sales_order_id": "SO-1", "warehouse": "WH-1"},
    )()
    with app.app_context():
        monkeypatch.setattr(database.session, "get", lambda model, item_id: order_item)
        with pytest.raises(ValueError, match="cantidad de cada línea"):
            _validate_mcp_delivery_line(
                {"sales_order_item_id": "SO-LINE-1", "qty": quantity},
                0,
                order,
                {},
            )


def test_mcp_delivery_rejecting_missing_order_rolls_back_idempotency_reservation(entorno_contable_aislado):
    app = entorno_contable_aislado.app
    payload = {
        "company_id": "cacao",
        "sales_order_id": "ORDER-MISSING",
        "posting_date": "2026-12-15",
        "lines": [{"sales_order_item_id": "SO-LINE-MISSING", "qty": 1}],
    }
    idempotency_key = "mcp-rejected-dispatch"

    with app.test_request_context("/"):
        admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        login_user(admin)
        key_digest = sha256(f"{admin.id}\0cacao\0{idempotency_key}".encode()).hexdigest()[:40]
        config_key = f"mcp_d_n_{key_digest}"
        from cacao_accounting.ventas.services import create_delivery_note_draft_via_mcp

        with pytest.raises(ValueError, match="orden de venta debe estar aprobada"):
            create_delivery_note_draft_via_mcp(payload, idempotency_key=idempotency_key)

    assert database.session.execute(database.select(CacaoConfig).filter_by(key=config_key)).scalar_one_or_none() is None


def test_mcp_receipt_draft_uses_approved_order_and_does_not_move_stock(entorno_contable_aislado):
    from cacao_accounting.database import (
        AccountingPeriod,
        DocumentRelation,
        Item,
        Party,
        PurchaseOrder,
        PurchaseOrderItem,
        StockBin,
        UOM,
        Warehouse,
    )

    scenario = entorno_contable_aislado
    app = scenario.app
    with app.app_context():
        company_id = "cacao"
        period = database.session.execute(database.select(AccountingPeriod).filter_by(entity=company_id)).scalars().first()
        assert period is not None
        posting_date = period.start
        supplier_id = database.session.execute(database.select(Party).filter_by(code="PRV001")).scalar_one().id
        item = database.session.execute(database.select(Item).filter_by(code="ART01")).scalar_one()
        item_code = item.code
        item_name = item.name
        uom_code = database.session.execute(database.select(UOM).filter_by(code="UND")).scalar_one().code
        warehouse_code = database.session.execute(database.select(Warehouse).filter_by(code="BOD01")).scalar_one().code
        order = PurchaseOrder(
            company=company_id,
            posting_date=posting_date,
            docstatus=1,
            status="open",
            supplier_id=supplier_id,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(order)
        database.session.flush()
        order_item = PurchaseOrderItem(
            purchase_order_id=order.id,
            item_code=item_code,
            item_name=item_name,
            qty=Decimal("5"),
            qty_in_base_uom=Decimal("5"),
            uom=uom_code,
            rate=Decimal("10"),
            amount=Decimal("50"),
            warehouse=warehouse_code,
        )
        database.session.add(order_item)
        database.session.commit()
        order_id, order_item_id = order.id, order_item.id
        stock_count = len(database.session.execute(database.select(StockBin)).scalars().all())

    with app.test_request_context("/"):
        admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        login_user(admin)
        result = create_purchase_receipt_draft_via_mcp(
            {
                "company_id": company_id,
                "purchase_order_id": order_id,
                "posting_date": posting_date.isoformat(),
                "lines": [{"purchase_order_item_id": order_item_id, "qty": 2, "warehouse": warehouse_code}],
            },
            idempotency_key="receipt-happy-path",
        )
        repeated = create_purchase_receipt_draft_via_mcp(
            {
                "company_id": company_id,
                "purchase_order_id": order_id,
                "posting_date": posting_date.isoformat(),
                "lines": [{"purchase_order_item_id": order_item_id, "qty": 2, "warehouse": warehouse_code}],
            },
            idempotency_key="receipt-happy-path",
        )

    assert repeated["id"] == result["id"]
    assert result["docstatus"] == 0
    assert Decimal(result["total_qty"]) == Decimal("2")
    with app.app_context():
        receipt = database.session.get(PurchaseReceipt, result["id"])
        assert receipt is not None and receipt.docstatus == 0
        _assert_mcp_created_audit(receipt)
        assert (
            database.session.execute(
                database.select(DocumentRelation).filter_by(
                    source_type="purchase_order", source_id=order_id, target_id=receipt.id, status="active"
                )
            ).scalar_one_or_none()
            is not None
        )
        assert len(database.session.execute(database.select(StockBin)).scalars().all()) == stock_count


def test_mcp_delivery_draft_uses_approved_sales_order_without_moving_stock(entorno_contable_aislado):
    from cacao_accounting.database import (
        AccountingPeriod,
        DeliveryNote,
        DocumentRelation,
        Item,
        Party,
        SalesOrder,
        SalesOrderItem,
        StockBin,
        UOM,
        Warehouse,
    )
    from cacao_accounting.ventas.services import create_delivery_note_draft_via_mcp

    app = entorno_contable_aislado.app
    with app.app_context():
        company_id = "cacao"
        period = database.session.execute(database.select(AccountingPeriod).filter_by(entity=company_id)).scalars().first()
        assert period is not None
        posting_date = period.start
        customer_id = database.session.execute(database.select(Party).filter_by(code="CLI001")).scalar_one().id
        item = database.session.execute(database.select(Item).filter_by(code="ART01")).scalar_one()
        item.is_sale_item = True
        uom_code = database.session.execute(database.select(UOM).filter_by(code="UND")).scalar_one().code
        warehouse_code = database.session.execute(database.select(Warehouse).filter_by(code="BOD01")).scalar_one().code
        order = SalesOrder(
            company=company_id,
            customer_id=customer_id,
            customer_name="Cliente Principal SA",
            posting_date=posting_date,
            transaction_currency="NIO",
            base_currency="NIO",
            docstatus=1,
            status="open",
        )
        database.session.add(order)
        database.session.flush()
        order_item = SalesOrderItem(
            sales_order_id=order.id,
            item_code=item.code,
            item_name=item.name,
            qty=Decimal("5"),
            qty_in_base_uom=Decimal("5"),
            uom=uom_code,
            rate=Decimal("10"),
            amount=Decimal("50"),
            warehouse=warehouse_code,
        )
        database.session.add(order_item)
        database.session.commit()
        order_id, order_item_id = order.id, order_item.id
        stock_count = len(database.session.execute(database.select(StockBin)).scalars().all())

    with app.test_request_context("/"):
        admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        login_user(admin)
        result = create_delivery_note_draft_via_mcp(
            {
                "company_id": company_id,
                "sales_order_id": order_id,
                "posting_date": posting_date.isoformat(),
                "lines": [{"sales_order_item_id": order_item_id, "qty": 2}],
            },
            idempotency_key="delivery-happy-path",
        )
        repeated = create_delivery_note_draft_via_mcp(
            {
                "company_id": company_id,
                "sales_order_id": order_id,
                "posting_date": posting_date.isoformat(),
                "lines": [{"sales_order_item_id": order_item_id, "qty": 2}],
            },
            idempotency_key="delivery-happy-path",
        )

    assert repeated["id"] == result["id"]
    assert result["docstatus"] == 0
    assert Decimal(result["total_qty"]) == Decimal("2")
    with app.app_context():
        note = database.session.get(DeliveryNote, result["id"])
        assert note is not None and note.docstatus == 0
        _assert_mcp_created_audit(note)
        assert (
            database.session.execute(
                database.select(DocumentRelation).filter_by(
                    source_type="sales_order", source_id=order_id, target_id=note.id, status="active"
                )
            ).scalar_one_or_none()
            is not None
        )
        assert len(database.session.execute(database.select(StockBin)).scalars().all()) == stock_count


@pytest.mark.parametrize(
    ("invoice_qty", "expected_evidence_status"),
    [(Decimal("10"), "match"), (Decimal("12"), "difference")],
)
def test_mcp_invoice_draft_reuses_approved_order_and_receipt_without_posting(
    entorno_contable_aislado, invoice_qty, expected_evidence_status
):
    from cacao_accounting.compras.services import create_purchase_invoice_draft_via_mcp
    from cacao_accounting.compras.purchase_reconciliation_service import get_purchase_invoice_review_evidence
    from cacao_accounting.database import (
        AccountingPeriod,
        DocumentRelation,
        GLEntry,
        Item,
        Party,
        PurchaseOrder,
        PurchaseOrderItem,
        PurchaseReceipt,
        PurchaseReceiptItem,
        UOM,
        Warehouse,
    )
    from cacao_accounting.document_flow.service import create_document_relation

    app = entorno_contable_aislado.app
    with app.app_context():
        company_id = "cacao"
        period = database.session.execute(database.select(AccountingPeriod).filter_by(entity=company_id)).scalars().first()
        assert period is not None
        posting_date = period.start
        supplier_id = database.session.execute(database.select(Party).filter_by(code="PRV001")).scalar_one().id
        item = database.session.execute(database.select(Item).filter_by(code="ART01")).scalar_one()
        item.is_purchase_item = True
        uom_code = database.session.execute(database.select(UOM).filter_by(code="UND")).scalar_one().code
        warehouse_code = database.session.execute(database.select(Warehouse).filter_by(code="BOD01")).scalar_one().code
        order = PurchaseOrder(
            company=company_id,
            posting_date=posting_date,
            docstatus=1,
            status="open",
            supplier_id=supplier_id,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(order)
        database.session.flush()
        order_item = PurchaseOrderItem(
            purchase_order_id=order.id,
            item_code=item.code,
            item_name=item.name,
            qty=Decimal("10"),
            qty_in_base_uom=Decimal("10"),
            uom=uom_code,
            rate=Decimal("10"),
            amount=Decimal("100"),
            warehouse=warehouse_code,
        )
        database.session.add(order_item)
        database.session.flush()
        receipt = PurchaseReceipt(
            company=company_id,
            document_no="PR-MCP-SOURCE",
            posting_date=posting_date,
            docstatus=1,
            supplier_id=supplier_id,
            purchase_order_id=order.id,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(receipt)
        database.session.flush()
        receipt_item = PurchaseReceiptItem(
            purchase_receipt_id=receipt.id,
            item_code=item.code,
            item_name=item.name,
            qty=Decimal("10"),
            qty_in_base_uom=Decimal("10"),
            uom=uom_code,
            rate=Decimal("10"),
            amount=Decimal("100"),
            warehouse=warehouse_code,
        )
        database.session.add(receipt_item)
        database.session.flush()
        create_document_relation(
            source_type="purchase_order",
            source_id=order.id,
            source_item_id=order_item.id,
            target_type="purchase_receipt",
            target_id=receipt.id,
            target_item_id=receipt_item.id,
            qty=Decimal("10"),
            uom=uom_code,
            rate=Decimal("10"),
            amount=Decimal("100"),
        )
        database.session.commit()
        order_id, receipt_id, receipt_item_id = order.id, receipt.id, receipt_item.id
        ledger_count = len(database.session.execute(database.select(GLEntry)).scalars().all())

    payload = {
        "company_id": company_id,
        "supplier_id": supplier_id,
        "supplier_invoice_no": "SUP-MCP-INV-1",
        "posting_date": posting_date.isoformat(),
        "purchase_order_id": order_id,
        "purchase_receipt_id": receipt_id,
        "transaction_currency": "NIO",
        "lines": [{"item_code": "ART01", "receipt_item_id": receipt_item_id, "qty": invoice_qty, "rate": 10}],
    }
    with app.test_request_context("/"):
        admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        login_user(admin)
        result = create_purchase_invoice_draft_via_mcp(payload, idempotency_key="invoice-golden-case")
        repeated = create_purchase_invoice_draft_via_mcp(payload, idempotency_key="invoice-golden-case")

    assert result["docstatus"] == 0
    assert repeated["id"] == result["id"]
    with app.app_context():
        invoice = database.session.get(PurchaseInvoice, result["id"])
        assert invoice is not None and invoice.docstatus == 0
        evidence = get_purchase_invoice_review_evidence(invoice.id, company_id)
        assert evidence["status"] == expected_evidence_status
        assert evidence["informational_only"] is True
        assert Decimal(evidence["lines"][0]["invoice_qty"]) == invoice_qty
        assert Decimal(evidence["lines"][0]["received_qty"]) == Decimal("10")
        assert Decimal(evidence["lines"][0]["ordered_qty"]) == Decimal("10")
        assert evidence["lines"][0]["quantity_status"] == expected_evidence_status
        _assert_mcp_created_audit(invoice)
        assert invoice.purchase_order_id == order_id
        assert invoice.purchase_receipt_id == receipt_id
        assert len(database.session.execute(database.select(PurchaseInvoice)).scalars().all()) == 1
        assert len(database.session.execute(database.select(GLEntry)).scalars().all()) == ledger_count
        relation = database.session.execute(
            database.select(DocumentRelation).filter_by(
                source_type="purchase_receipt", source_id=receipt_id, target_id=invoice.id, status="active"
            )
        ).scalar_one()
        assert Decimal(relation.qty_in_base_uom) == Decimal("10")
        assert Decimal(relation.amount) == Decimal("100")


def test_mcp_sales_invoice_draft_uses_approved_delivery_note_without_posting(entorno_contable_aislado):
    from cacao_accounting.database import (
        AccountingPeriod,
        DeliveryNote,
        DeliveryNoteItem,
        DocumentRelation,
        GLEntry,
        Item,
        Party,
        SalesInvoice,
        SalesOrder,
        SalesOrderItem,
        StockBin,
        UOM,
        Warehouse,
    )
    from cacao_accounting.document_flow.service import create_document_relation
    from cacao_accounting.ventas.services import create_sales_invoice_draft_via_mcp

    app = entorno_contable_aislado.app
    with app.app_context():
        company_id = "cacao"
        period = database.session.execute(database.select(AccountingPeriod).filter_by(entity=company_id)).scalars().first()
        assert period is not None
        posting_date = period.start
        customer_id = database.session.execute(database.select(Party).filter_by(code="CLI001")).scalar_one().id
        item = database.session.execute(database.select(Item).filter_by(code="ART01")).scalar_one()
        item.is_sale_item = True
        uom_code = database.session.execute(database.select(UOM).filter_by(code="UND")).scalar_one().code
        warehouse_code = database.session.execute(database.select(Warehouse).filter_by(code="BOD01")).scalar_one().code
        order = SalesOrder(
            company=company_id,
            customer_id=customer_id,
            customer_name="Cliente Principal SA",
            posting_date=posting_date,
            transaction_currency="NIO",
            base_currency="NIO",
            docstatus=1,
            status="open",
        )
        database.session.add(order)
        database.session.flush()
        order_item = SalesOrderItem(
            sales_order_id=order.id,
            item_code=item.code,
            item_name=item.name,
            qty=Decimal("5"),
            qty_in_base_uom=Decimal("5"),
            uom=uom_code,
            rate=Decimal("10"),
            amount=Decimal("50"),
            warehouse=warehouse_code,
        )
        database.session.add(order_item)
        database.session.flush()
        note = DeliveryNote(
            company=company_id,
            customer_id=customer_id,
            customer_name="Cliente Principal SA",
            sales_order_id=order.id,
            posting_date=posting_date,
            transaction_currency="NIO",
            base_currency="NIO",
            total=Decimal("20"),
            grand_total=Decimal("20"),
            docstatus=1,
            is_return=False,
        )
        database.session.add(note)
        database.session.flush()
        note_item = DeliveryNoteItem(
            delivery_note_id=note.id,
            item_code=item.code,
            item_name=item.name,
            qty=Decimal("2"),
            qty_in_base_uom=Decimal("2"),
            uom=uom_code,
            rate=Decimal("10"),
            amount=Decimal("20"),
            warehouse=warehouse_code,
        )
        database.session.add(note_item)
        database.session.flush()
        create_document_relation(
            source_type="sales_order",
            source_id=order.id,
            source_item_id=order_item.id,
            target_type="delivery_note",
            target_id=note.id,
            target_item_id=note_item.id,
            qty=Decimal("2"),
            uom=uom_code,
            rate=Decimal("10"),
            amount=Decimal("20"),
        )
        database.session.commit()
        delivery_id, delivery_item_id = note.id, note_item.id
        ledger_count = len(database.session.execute(database.select(GLEntry)).scalars().all())
        stock_count = len(database.session.execute(database.select(StockBin)).scalars().all())

    payload = {
        "company_id": company_id,
        "delivery_note_id": delivery_id,
        "posting_date": posting_date.isoformat(),
        "lines": [{"delivery_note_item_id": delivery_item_id, "qty": 2}],
    }
    with app.test_request_context("/"):
        admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        login_user(admin)
        result = create_sales_invoice_draft_via_mcp(payload, idempotency_key="sales-invoice-happy-path")
        repeated = create_sales_invoice_draft_via_mcp(payload, idempotency_key="sales-invoice-happy-path")

    assert result["docstatus"] == 0
    assert repeated["id"] == result["id"]
    with app.app_context():
        invoice = database.session.get(SalesInvoice, result["id"])
        assert invoice is not None and invoice.docstatus == 0
        _assert_mcp_created_audit(invoice)
        assert invoice.delivery_note_id == delivery_id
        assert len(database.session.execute(database.select(SalesInvoice)).scalars().all()) == 1
        assert len(database.session.execute(database.select(GLEntry)).scalars().all()) == ledger_count
        assert len(database.session.execute(database.select(StockBin)).scalars().all()) == stock_count
        assert (
            database.session.execute(
                database.select(DocumentRelation).filter_by(
                    source_type="delivery_note", source_id=delivery_id, target_id=invoice.id, status="active"
                )
            ).scalar_one_or_none()
            is not None
        )


def test_mcp_sales_order_draft_is_idempotent_audited_and_does_not_reserve_stock(entorno_contable_aislado):
    from cacao_accounting.database import (
        AccountingPeriod,
        CompanyParty,
        Item,
        ItemPrice,
        Party,
        PriceList,
        SalesOrder,
        StockBin,
    )
    from cacao_accounting.ventas.services import create_sales_order_draft_via_mcp

    app = entorno_contable_aislado.app
    with app.app_context():
        company_id = "cacao"
        period = database.session.execute(database.select(AccountingPeriod).filter_by(entity=company_id)).scalars().first()
        assert period is not None
        posting_date = period.start
        customer = database.session.execute(database.select(Party).filter_by(code="CLI001")).scalar_one()
        customer_link = database.session.execute(
            database.select(CompanyParty).filter_by(company=company_id, party_id=customer.id)
        ).scalar_one()
        price_list = PriceList(
            name="MCP sales test",
            company=company_id,
            currency="NIO",
            is_selling=True,
            is_buying=False,
            is_default=True,
            is_active=True,
        )
        database.session.add(price_list)
        database.session.flush()
        customer_link.default_price_list_id = price_list.id
        database.session.add(ItemPrice(item_code="ART01", price_list_id=price_list.id, uom="UND", price=Decimal("100")))
        item = database.session.execute(database.select(Item).filter_by(code="ART01")).scalar_one()
        item.is_sale_item = True
        database.session.commit()
        stock_count = len(database.session.execute(database.select(StockBin)).scalars().all())
        customer_id = customer.id

    payload = {
        "company_id": company_id,
        "customer_id": customer_id,
        "posting_date": posting_date.isoformat(),
        "transaction_currency": "NIO",
        "lines": [{"item_code": "ART01", "qty": 2, "uom": "UND", "warehouse": "BOD01"}],
    }
    with app.test_request_context("/"):
        admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        login_user(admin)
        result = create_sales_order_draft_via_mcp(payload, idempotency_key="sales-order-happy-path")
        repeated = create_sales_order_draft_via_mcp(payload, idempotency_key="sales-order-happy-path")

    assert result["docstatus"] == 0
    assert repeated["id"] == result["id"]
    assert Decimal(result["total_qty"]) == Decimal("2")
    with app.app_context():
        order = database.session.get(SalesOrder, result["id"])
        assert order is not None and order.docstatus == 0
        _assert_mcp_created_audit(order)
        assert len(database.session.execute(database.select(SalesOrder)).scalars().all()) == 1
        assert len(database.session.execute(database.select(StockBin)).scalars().all()) == stock_count


def test_mcp_purchase_order_draft_is_idempotent_audited_and_does_not_post(entorno_contable_aislado, monkeypatch):
    from types import SimpleNamespace

    from cacao_accounting.database import AccountingPeriod, GLEntry, Item, Party, PurchaseOrder, StockBin, Warehouse
    from cacao_accounting.compras import services as purchase_services

    app = entorno_contable_aislado.app
    with app.app_context():
        company_id = "cacao"
        period = database.session.execute(database.select(AccountingPeriod).filter_by(entity=company_id)).scalars().first()
        assert period is not None
        posting_date = period.start
        supplier = database.session.execute(database.select(Party).filter_by(code="PRV001")).scalar_one()
        item = database.session.execute(database.select(Item).filter_by(code="ART01")).scalar_one()
        item.is_purchase_item = True
        warehouse = database.session.execute(database.select(Warehouse).filter_by(code="BOD01")).scalar_one()
        database.session.commit()
        ledger_count = len(database.session.execute(database.select(GLEntry)).scalars().all())
        stock_count = len(database.session.execute(database.select(StockBin)).scalars().all())
        supplier_id, item_code, warehouse_code = supplier.id, item.code, warehouse.code

    monkeypatch.setattr(purchase_services, "get_purchase_sourcing_config", lambda: SimpleNamespace(require_comparison=False))
    payload = {
        "company_id": company_id,
        "supplier_id": supplier_id,
        "posting_date": posting_date.isoformat(),
        "transaction_currency": "NIO",
        "lines": [{"item_code": item_code, "qty": 3, "rate": 12, "uom": "UND", "warehouse": warehouse_code}],
    }
    with app.test_request_context("/"):
        admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        login_user(admin)
        line = dict(payload["lines"][0], qty=1, rate=350)
        discounted = dict(payload, lines=[line] * 11 + [dict(line, rate=600, discount_amount=300)])
        saved = purchase_services.create_purchase_order_draft_via_mcp(discounted, idempotency_key="discount-order")
        assert Decimal(saved["grand_total"]) == Decimal("4150")
        order = database.session.get(PurchaseOrder, saved["id"])
        edit = dict(company_id=company_id, order_id=order.id, expected_version=order.version, lines=[dict(line, qty=2)])
        updated = purchase_services.update_purchase_order_draft_via_mcp(edit)
        database.session.commit()
        assert updated["id"] == saved["id"] and updated["document_no"] == saved["document_no"]
        assert Decimal(updated["grand_total"]) == Decimal("700") and len(updated["lines"]) == 1
        assert updated["version"] > edit["expected_version"]
        with pytest.raises(ValueError):
            purchase_services.update_purchase_order_draft_via_mcp(edit)
        database.session.rollback()
        with pytest.raises(ValueError):
            purchase_services.create_purchase_order_draft_via_mcp(
                dict(payload, lines=[dict(line, discount_percentage=10, discount_amount=20)]),
                idempotency_key="invalid-discount",
            )
        result = purchase_services.create_purchase_order_draft_via_mcp(payload, idempotency_key="purchase-order-happy-path")
        repeated = purchase_services.create_purchase_order_draft_via_mcp(payload, idempotency_key="purchase-order-happy-path")
        with pytest.raises(ValueError, match="datos distintos"):
            purchase_services.create_purchase_order_draft_via_mcp(
                {**payload, "remarks": "Changed after first attempt"}, idempotency_key="purchase-order-happy-path"
            )

    assert result["docstatus"] == 0
    assert result["status"] == "draft"
    assert repeated["id"] == result["id"]
    assert Decimal(result["total_qty"]) == Decimal("3")
    assert Decimal(result["grand_total"]) == Decimal("36")
    with app.app_context():
        order = database.session.get(PurchaseOrder, result["id"])
        assert order is not None and order.docstatus == 0
        _assert_mcp_created_audit(order)
        assert len(database.session.execute(database.select(GLEntry)).scalars().all()) == ledger_count
        assert len(database.session.execute(database.select(StockBin)).scalars().all()) == stock_count


def test_mcp_purchase_order_draft_respects_mandatory_sourcing_comparison(entorno_contable_aislado, monkeypatch):
    from types import SimpleNamespace

    from cacao_accounting.database import AccountingPeriod, Item, Party, PurchaseOrder
    from cacao_accounting.compras import services as purchase_services

    app = entorno_contable_aislado.app
    with app.app_context():
        period = database.session.execute(database.select(AccountingPeriod).filter_by(entity="cacao")).scalars().first()
        assert period is not None
        supplier = database.session.execute(database.select(Party).filter_by(code="PRV001")).scalar_one()
        item = database.session.execute(database.select(Item).filter_by(code="ART01")).scalar_one()
        item.is_purchase_item = True
        database.session.commit()
        posting_date = period.start.isoformat()
        supplier_id, item_code = supplier.id, item.code

    monkeypatch.setattr(purchase_services, "get_purchase_sourcing_config", lambda: SimpleNamespace(require_comparison=True))
    payload = {
        "company_id": "cacao",
        "supplier_id": supplier_id,
        "posting_date": posting_date,
        "transaction_currency": "NIO",
        "lines": [{"item_code": item_code, "qty": 1, "rate": 10, "uom": "UND"}],
    }
    with app.test_request_context("/"):
        admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        login_user(admin)
        with pytest.raises(ValueError, match="exige una adjudicación"):
            purchase_services.create_purchase_order_draft_via_mcp(payload, idempotency_key="purchase-order-no-award")

    with app.app_context():
        assert database.session.execute(database.select(PurchaseOrder)).scalars().all() == []
