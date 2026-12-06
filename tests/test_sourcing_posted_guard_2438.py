# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2438: sourcing link rows under submitted documents require the audited scope.

Comparison, draft/finalize, negotiation rounds and awards legitimately create
operational link/selection rows against documents that are already submitted
(docstatus=1) by design. With internal controls enforced those flows must pass
through the audited sourcing scope, while a direct insert outside it stays
blocked.
"""

from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import inspect, select, update

from cacao_accounting.compras import purchase_sourcing_service
from cacao_accounting.compras.purchase_request_comparison_service import (
    create_purchase_orders_from_comparison,
    create_purchase_request_comparison,
    finalize_purchase_request_comparison,
    save_purchase_request_comparison_draft,
)
from cacao_accounting.compras.purchase_sourcing_service import (
    create_purchase_quotation_award,
    open_negotiation_round,
)
from cacao_accounting.database import (
    CompanyParty,
    DocumentRelation,
    Party,
    PurchaseNegotiationRound,
    PurchaseQuotation,
    PurchaseQuotationAward,
    PurchaseQuotationAwardItem,
    PurchaseQuotationItem,
    PurchaseRequest,
    PurchaseRequestComparison,
    PurchaseOrder,
    PurchaseRequestComparisonLine,
    PurchaseRequestComparisonOffer,
    PurchaseRequestItem,
    SupplierQuotation,
    SupplierQuotationItem,
    database,
)

FECHA = date(2026, 5, 15)


def _admin_id(entorno) -> str:
    """Return the seeded administrator user id."""
    return str(inspect(entorno.admin_user).identity[0])


def _seed_request_and_offer(entorno) -> dict[str, str]:
    """Seed an approved purchase request, one item and one submitted offer."""
    sufijo = uuid4().hex[:6]
    with entorno.app.app_context():
        solicitud = PurchaseRequest(
            company="cacao",
            document_no=f"REQ-2438-{sufijo}",
            requested_by="admin",
            posting_date=FECHA,
            docstatus=1,
        )
        database.session.add(solicitud)
        database.session.flush()
        linea_solicitud = PurchaseRequestItem(
            purchase_request_id=solicitud.id,
            item_code="ART01",
            item_name="Articulo comparativo",
            qty=Decimal("1"),
            qty_in_base_uom=Decimal("1"),
            uom="UND",
        )
        proveedor_id = str(database.session.execute(select(Party.id).filter_by(code="PRV001")).scalar_one())
        cotizacion = SupplierQuotation(
            company="cacao",
            posting_date=FECHA,
            docstatus=1,
            document_no=f"SC-2438-{sufijo}",
            supplier_id=proveedor_id,
            supplier_name=f"Proveedor {sufijo}",
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add_all([linea_solicitud, cotizacion])
        database.session.flush()
        database.session.add(
            SupplierQuotationItem(
                supplier_quotation_id=cotizacion.id,
                item_code="ART01",
                item_name="Articulo comparativo",
                qty=Decimal("1"),
                qty_in_base_uom=Decimal("1"),
                uom="UND",
                rate=Decimal("100"),
                amount=Decimal("100"),
            )
        )
        database.session.add(
            DocumentRelation(
                source_type="purchase_request",
                source_id=str(solicitud.id),
                target_type="supplier_quotation",
                target_id=str(cotizacion.id),
                company="cacao",
                qty=Decimal("1"),
                amount=Decimal("100"),
                relation_type="sourcing_offer",
                status="active",
            )
        )
        database.session.commit()
        return {
            "request_id": str(solicitud.id),
            "item_id": str(linea_solicitud.id),
            "quotation_id": str(cotizacion.id),
        }


def test_sourcing_scope_rejects_writes_to_another_comparison(entorno_contable_aislado):
    """El scope de sourcing no autoriza filas de otro comparativo."""
    from cacao_accounting.internal_control_service import sourcing_link_transition

    entorno = entorno_contable_aislado
    ids = _seed_request_and_offer(entorno)
    entorno.app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    user_id = _admin_id(entorno)
    with entorno.app.app_context():
        solicitud = database.session.get(PurchaseRequest, ids["request_id"])
        first = create_purchase_request_comparison(solicitud, [ids["quotation_id"]], user_id)
        second = create_purchase_request_comparison(solicitud, [ids["quotation_id"]], user_id)
        database.session.commit()

        with pytest.raises(ValueError):
            with sourcing_link_transition(first):
                second.used_at = FECHA
                database.session.flush()
        database.session.rollback()


def test_sourcing_scope_rejects_new_row_for_another_root(entorno_contable_aislado):
    """Una fila nueva debe pertenecer al documento raíz del scope."""
    from cacao_accounting.internal_control_service import sourcing_link_transition

    entorno = entorno_contable_aislado
    ids = _seed_request_and_offer(entorno)
    entorno.app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    user_id = _admin_id(entorno)
    with entorno.app.app_context():
        solicitud = database.session.get(PurchaseRequest, ids["request_id"])
        first = create_purchase_request_comparison(solicitud, [ids["quotation_id"]], user_id)
        second = create_purchase_request_comparison(solicitud, [ids["quotation_id"]], user_id)
        database.session.commit()

        with pytest.raises(ValueError, match="abastecimiento"):
            with sourcing_link_transition(first):
                database.session.add(
                    PurchaseRequestComparisonOffer(
                        comparison_id=second.id,
                        supplier_quotation_id=ids["quotation_id"],
                    )
                )
                database.session.flush()
        database.session.rollback()


def test_sourcing_scope_rejects_core_write_to_another_root(entorno_contable_aislado):
    """Core no puede modificar filas fuera de las raíces autorizadas."""
    from cacao_accounting.internal_control_service import sourcing_link_transition

    entorno = entorno_contable_aislado
    ids = _seed_request_and_offer(entorno)
    entorno.app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    user_id = _admin_id(entorno)
    with entorno.app.app_context():
        solicitud = database.session.get(PurchaseRequest, ids["request_id"])
        first = create_purchase_request_comparison(solicitud, [ids["quotation_id"]], user_id)
        second = create_purchase_request_comparison(solicitud, [ids["quotation_id"]], user_id)
        database.session.commit()

        with pytest.raises(ValueError, match="abastecimiento"):
            with sourcing_link_transition(first):
                with database.engine.begin() as connection:
                    connection.execute(
                        update(PurchaseRequestComparisonOffer)
                        .where(PurchaseRequestComparisonOffer.comparison_id == second.id)
                        .values(supplier_quotation_id=ids["quotation_id"])
                    )
        database.session.rollback()


def test_sourcing_scope_rejects_immutable_field_change(entorno_contable_aislado):
    """El scope no autoriza cambiar la relación raíz de una fila existente."""
    from cacao_accounting.internal_control_service import sourcing_link_transition

    entorno = entorno_contable_aislado
    ids = _seed_request_and_offer(entorno)
    entorno.app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    user_id = _admin_id(entorno)
    with entorno.app.app_context():
        solicitud = database.session.get(PurchaseRequest, ids["request_id"])
        comparison = create_purchase_request_comparison(solicitud, [ids["quotation_id"]], user_id)
        database.session.commit()

        with pytest.raises(ValueError, match="abastecimiento"):
            with sourcing_link_transition(comparison):
                comparison.purchase_request_id = ids["request_id"]
                comparison.company = "otra"
                database.session.flush()
        database.session.rollback()


def test_sourcing_scope_rejects_core_immutable_field_change(entorno_contable_aislado):
    """Core tampoco puede reescribir la compañía de una fila autorizada."""
    from cacao_accounting.internal_control_service import sourcing_link_transition

    entorno = entorno_contable_aislado
    ids = _seed_request_and_offer(entorno)
    entorno.app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    user_id = _admin_id(entorno)
    with entorno.app.app_context():
        solicitud = database.session.get(PurchaseRequest, ids["request_id"])
        comparison = create_purchase_request_comparison(solicitud, [ids["quotation_id"]], user_id)
        database.session.commit()

        with pytest.raises(ValueError, match="abastecimiento"):
            with sourcing_link_transition(comparison):
                with database.engine.begin() as connection:
                    connection.execute(
                        update(PurchaseRequestComparison)
                        .where(PurchaseRequestComparison.id == comparison.id)
                        .values(company="otra")
                    )
        database.session.rollback()


def test_comparison_lifecycle_with_controls_enforced(entorno_contable_aislado):
    """Create, draft-save and finalize a comparison under enforced guards."""
    entorno = entorno_contable_aislado
    ids = _seed_request_and_offer(entorno)
    entorno.app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    user_id = _admin_id(entorno)
    with entorno.app.app_context():
        solicitud = database.session.get(PurchaseRequest, ids["request_id"])
        comparativo = create_purchase_request_comparison(solicitud, [ids["quotation_id"]], user_id)
        database.session.commit()
        assert (
            database.session.execute(select(PurchaseRequestComparisonOffer).filter_by(comparison_id=comparativo.id))
            .scalar_one()
            .supplier_quotation_id
            == ids["quotation_id"]
        )

        save_purchase_request_comparison_draft(
            comparativo,
            {ids["item_id"]: ids["quotation_id"]},
            {ids["item_id"]: None},
            user_id,
        )
        database.session.commit()
        linea = database.session.execute(
            select(PurchaseRequestComparisonLine).filter_by(comparison_id=comparativo.id)
        ).scalar_one()
        assert linea.selected_supplier_quotation_id == ids["quotation_id"]

        finalize_purchase_request_comparison(comparativo, user_id, True)
        database.session.commit()
        assert comparativo.status == "finalized"
        assert comparativo.authorized_at is not None
        assert linea.authorized_by == user_id

        orders = create_purchase_orders_from_comparison(comparativo, user_id)
        database.session.commit()
        assert len(orders) == 1
        assert database.session.execute(select(PurchaseOrder).filter_by(id=orders[0].id)).scalar_one().id == orders[0].id
        assert comparativo.status == "used"
        assert comparativo.used_at is not None


def test_direct_comparison_insert_stays_blocked_with_controls(entorno_contable_aislado):
    """Without the audited sourcing scope a direct comparison insert is rejected."""
    entorno = entorno_contable_aislado
    ids = _seed_request_and_offer(entorno)
    entorno.app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    sufijo = uuid4().hex[:6]
    with entorno.app.app_context():
        database.session.add(
            PurchaseRequestComparison(
                company="cacao",
                purchase_request_id=ids["request_id"],
                document_no=f"CMP-2438-{sufijo}",
                posting_date=FECHA,
                status="draft",
            )
        )
        with pytest.raises(ValueError, match="inmutables"):
            database.session.flush()
        database.session.rollback()


def test_negotiation_round_and_award_with_controls_enforced(entorno_contable_aislado, monkeypatch):
    """Open a negotiation round and award under enforced guards."""
    entorno = entorno_contable_aislado
    monkeypatch.setattr(
        purchase_sourcing_service,
        "get_purchase_sourcing_config",
        lambda: SimpleNamespace(minimum_offers=1),
    )
    sufijo = uuid4().hex[:6]
    with entorno.app.app_context():
        supplier = Party(code=f"PRV-{sufijo}", name="Proveedor 2438", is_supplier=True, is_active=True)
        database.session.add(supplier)
        database.session.flush()
        database.session.add(CompanyParty(company="cacao", party_id=supplier.id, is_active=True))
        rfq = PurchaseQuotation(
            company="cacao",
            posting_date=FECHA,
            docstatus=1,
            document_no=f"RFQ-2438-{sufijo}",
            transaction_currency="NIO",
            base_currency="NIO",
        )
        database.session.add(rfq)
        database.session.flush()
        linea = PurchaseQuotationItem(
            purchase_quotation_id=rfq.id,
            item_code="ART01",
            item_name="Articulo",
            qty=Decimal("10"),
            qty_in_base_uom=Decimal("10"),
            uom="UND",
            rate=Decimal("10"),
            amount=Decimal("100"),
        )
        database.session.add(linea)
        database.session.commit()
        rfq_id = str(rfq.id)
        line_id = str(linea.id)
        supplier_id = str(supplier.id)

    entorno.app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    with entorno.app.app_context():
        round_record = open_negotiation_round(rfq_id, _admin_id(entorno))
        database.session.commit()
        assert round_record.round_number == 1

        offer = SupplierQuotation(
            company="cacao",
            posting_date=FECHA,
            docstatus=1,
            document_no=f"OFR-2438-{sufijo}",
            supplier_id=supplier_id,
            supplier_name="Proveedor 2438",
            purchase_quotation_id=rfq_id,
            negotiation_round_id=round_record.id,
            transaction_currency="NIO",
            base_currency="NIO",
        )
        database.session.add(offer)
        database.session.flush()
        database.session.add(
            SupplierQuotationItem(
                supplier_quotation_id=offer.id,
                item_code="ART01",
                item_name="Articulo",
                qty=Decimal("10"),
                qty_in_base_uom=Decimal("10"),
                uom="UND",
                rate=Decimal("10"),
                amount=Decimal("100"),
            )
        )
        database.session.commit()
        offer_id = str(offer.id)

        rfq = database.session.get(PurchaseQuotation, rfq_id)
        award = create_purchase_quotation_award(rfq, {line_id: offer_id}, None)
        database.session.commit()
        assert (
            database.session.execute(select(PurchaseNegotiationRound).filter_by(purchase_quotation_id=rfq_id))
            .scalars()
            .one()
            .status
            == "closed"
        )
        assert (
            database.session.execute(select(PurchaseQuotationAwardItem).filter_by(award_id=award.id))
            .scalar_one()
            .supplier_quotation_id
            == offer_id
        )
        assert database.session.execute(select(PurchaseQuotationAward).filter_by(id=award.id)).scalar_one() is not None
