# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Servicios para comparar cotizaciones de proveedor desde una solicitud de compra."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Any

from sqlalchemy import or_

from cacao_accounting.database import (
    DocumentRelation,
    PurchaseRequest,
    PurchaseRequestComparisonLine,
    PurchaseRequestComparison,
    PurchaseRequestComparisonOffer,
    PurchaseRequestItem,
    PurchaseOrder,
    PurchaseOrderItem,
    SupplierQuotation,
    SupplierQuotationItem,
    database,
)
from cacao_accounting.currency_precision import quantize_currency_amount
from cacao_accounting.document_flow import create_document_relation, create_target_document, lock_document_flow_document
from cacao_accounting.document_flow.service import pending_qty
from cacao_accounting.document_flow.context import company_currency
from cacao_accounting.document_identifiers import assign_document_identifier
from cacao_accounting.internal_control_service import sourcing_link_transition
from cacao_accounting.numbers import quantize_base_rate


from cacao_accounting.i18n import _
from cacao_accounting.database.utc import utcnow


def purchase_quotation_ids_for_request(purchase_request: PurchaseRequest) -> set[str]:
    """Return active RFQ identifiers derived from a purchase request."""
    rows = database.session.execute(
        database.select(DocumentRelation.target_id).where(
            DocumentRelation.source_type == "purchase_request",
            DocumentRelation.source_id == purchase_request.id,
            DocumentRelation.target_type == "purchase_quotation",
            DocumentRelation.status == "active",
        )
    ).scalars()
    return set(rows)


def supplier_quotations_for_request(purchase_request: PurchaseRequest) -> list[SupplierQuotation]:
    """Return submitted supplier quotations linked directly or through request RFQs."""
    direct_offer_ids = database.select(DocumentRelation.target_id).where(
        DocumentRelation.source_type == "purchase_request",
        DocumentRelation.source_id == purchase_request.id,
        DocumentRelation.target_type == "supplier_quotation",
        DocumentRelation.status == "active",
    )
    rfq_ids = purchase_quotation_ids_for_request(purchase_request)
    if not rfq_ids and not database.session.execute(direct_offer_ids.limit(1)).scalar_one_or_none():
        return []
    related_offer_ids = database.select(DocumentRelation.target_id).where(
        DocumentRelation.source_type == "purchase_quotation",
        DocumentRelation.source_id.in_(rfq_ids),
        DocumentRelation.target_type == "supplier_quotation",
        DocumentRelation.status == "active",
    )
    statement = database.select(SupplierQuotation).where(
        SupplierQuotation.company == purchase_request.company,
        SupplierQuotation.docstatus == 1,
        or_(
            SupplierQuotation.id.in_(direct_offer_ids),
            SupplierQuotation.purchase_quotation_id.in_(rfq_ids),
            SupplierQuotation.id.in_(related_offer_ids),
        ),
    )
    return list(
        database.session.execute(
            statement.order_by(SupplierQuotation.supplier_name, SupplierQuotation.document_no, SupplierQuotation.id)
        )
        .scalars()
        .all()
    )


def _supplier_quotation_item_key(item: SupplierQuotationItem) -> tuple[str | None, ...]:
    """Return the stable commercial identity for a supplier quotation line."""
    return _request_item_key(item)


def _supplier_quotation_item_at_occurrence(
    items: Sequence[SupplierQuotationItem], key: tuple[str | None, ...], occurrence: int
) -> SupplierQuotationItem | None:
    """Return the line matching a commercial identity and occurrence."""
    matching_items = [item for item in items if _supplier_quotation_item_key(item) == key]
    return matching_items[occurrence] if occurrence < len(matching_items) else None


def create_purchase_request_comparison(
    purchase_request: PurchaseRequest,
    supplier_quotation_ids: Sequence[str],
    user_id: str | None,
) -> PurchaseRequestComparison:
    """Create a comparison under the audited sourcing-link scope (#2438)."""
    with sourcing_link_transition(purchase_request):
        return _create_purchase_request_comparison_impl(purchase_request, supplier_quotation_ids, user_id)


def _create_purchase_request_comparison_impl(
    purchase_request: PurchaseRequest,
    supplier_quotation_ids: Sequence[str],
    user_id: str | None,
) -> PurchaseRequestComparison:
    """Persist a comparison with selected offers belonging to the request.

    A request may need several comparisons when offers arrive in batches or a
    previous offer set is rejected. Closed comparison lines determine whether
    the request can be closed; the comparison header is not unique per request.
    """
    if purchase_request.docstatus != 1:
        raise ValueError(_("Solo se pueden comparar Solicitudes de Compra aprobadas."))
    candidates = {quotation.id: quotation for quotation in supplier_quotations_for_request(purchase_request)}
    selected_ids = set(supplier_quotation_ids)
    if not selected_ids or not selected_ids.issubset(candidates):
        raise ValueError(_("Seleccione únicamente cotizaciones de proveedor asociadas a la Solicitud de Compra."))

    comparison = PurchaseRequestComparison(
        company=purchase_request.company,
        purchase_request_id=purchase_request.id,
        posting_date=purchase_request.posting_date,
        status="draft",
        created_by=user_id,
    )
    database.session.add(comparison)
    database.session.flush()
    assign_document_identifier(
        document=comparison,
        entity_type="purchase_request_comparison",
        posting_date_raw=comparison.posting_date,
        naming_series_id=None,
    )
    for quotation_id in sorted(selected_ids):
        database.session.add(
            PurchaseRequestComparisonOffer(
                comparison_id=comparison.id,
                supplier_quotation_id=quotation_id,
                created_by=user_id,
            )
        )
    database.session.flush()
    return comparison


def supplier_quotations_for_comparison(comparison_id: str) -> list[SupplierQuotation]:
    """Return the persisted offers in comparison display order."""
    comparison = database.session.get(PurchaseRequestComparison, comparison_id)
    if comparison is None:
        return []
    offer_ids = database.select(PurchaseRequestComparisonOffer.supplier_quotation_id).where(
        PurchaseRequestComparisonOffer.comparison_id == comparison_id
    )
    return list(
        database.session.execute(
            database.select(SupplierQuotation)
            .where(
                SupplierQuotation.id.in_(offer_ids),
                SupplierQuotation.company == comparison.company,
                SupplierQuotation.docstatus == 1,
            )
            .order_by(SupplierQuotation.supplier_name, SupplierQuotation.document_no, SupplierQuotation.id)
        )
        .scalars()
        .all()
    )


def _request_item_key(item: PurchaseRequestItem) -> tuple[str | None, ...]:
    """Return the stable commercial identity for a purchase-request line."""
    return (
        item.item_code,
        item.uom,
        item.warehouse,
        item.description,
    )


def _line_coverage_qty(line_or_item: Any) -> Decimal:
    """Return a line quantity normalized to base UOM for coverage comparison."""
    if getattr(line_or_item, "qty_in_base_uom", None) is not None:
        return Decimal(str(line_or_item.qty_in_base_uom))
    return Decimal(str(getattr(line_or_item, "qty", 0) or 0))


def _request_item_offer_line(
    item: PurchaseRequestItem,
    occurrence: int,
    offer_items: Mapping[str, Sequence[SupplierQuotationItem]],
    offer_id: str,
) -> SupplierQuotationItem | None:
    """Return the supplier line matching a request item commercial identity."""
    key = _request_item_key(item)
    matching = [line for line in offer_items.get(offer_id, ()) if _request_item_key(line) == key]
    return matching[occurrence] if occurrence < len(matching) else None


def _conversion_payload(
    base_rate: Decimal,
    exchange_rate: Decimal,
    exchange_rate_date: Any,
    source: str,
) -> dict[str, Any]:
    """Empaqueta la conversión efectiva aplicada a una tarifa de oferta."""
    return {
        "base_rate": Decimal(base_rate),
        "exchange_rate": Decimal(exchange_rate),
        "exchange_rate_date": exchange_rate_date,
        "exchange_rate_source": source,
    }


def comparison_line_conversion(
    offer: SupplierQuotation,
    line: SupplierQuotationItem,
    company: str,
    comparison_date: Any,
) -> dict[str, Any]:
    """Resuelve la tarifa funcional y la conversión efectivamente aplicada.

    ``exchange_rate_source`` identifica el origen de la tasa expuesta:
    ``stored`` (``base_rate`` guardado en la línea), ``same_currency``,
    ``document`` (tasa de la cotización) o ``lookup`` (tasa consultada para
    la fecha de comparación, #1942).
    """
    rate = Decimal(str(line.rate or 0))
    base_currency = company_currency(company)
    transaction_currency = offer.transaction_currency or base_currency
    conversion_date = offer.posting_date or comparison_date
    stored_base_rate = Decimal(str(line.base_rate or 0))
    if stored_base_rate > 0:
        implied_rate = (stored_base_rate / rate) if rate else Decimal("1")
        return _conversion_payload(stored_base_rate, implied_rate, conversion_date, "stored")
    if not transaction_currency or not base_currency or transaction_currency == base_currency:
        return _conversion_payload(rate, Decimal("1"), None, "same_currency")

    document_exchange_rate = Decimal(str(getattr(offer, "exchange_rate", 0) or 0))
    if document_exchange_rate > 0:
        return _conversion_payload(
            rate * document_exchange_rate,
            document_exchange_rate,
            conversion_date,
            "document",
        )

    from cacao_accounting.contabilidad.posting import PostingError, _lookup_exchange_rate_details

    try:
        exchange_rate, exchange_rate_date = _lookup_exchange_rate_details(
            transaction_currency,
            base_currency,
            conversion_date,
        )
    except PostingError as exc:
        raise ValueError(
            _("No existe tipo de cambio para comparar una oferta en %(transaction_currency)s contra %(base_currency)s.")
            % {"transaction_currency": transaction_currency, "base_currency": base_currency}
        ) from exc
    return _conversion_payload(rate * exchange_rate, exchange_rate, exchange_rate_date, "lookup")


def comparison_line_base_rate(
    offer: SupplierQuotation,
    line: SupplierQuotationItem,
    company: str,
    comparison_date: Any,
) -> Decimal:
    """Resolve a supplier line rate in the company's base currency."""
    return comparison_line_conversion(offer, line, company, comparison_date)["base_rate"]


def comparison_line_base_unit_rate(
    offer: SupplierQuotation,
    line: SupplierQuotationItem,
    company: str,
    comparison_date: Any,
) -> Decimal:
    """Tarifa en moneda base por unidad base del artículo.

    Dos ofertas pueden cubrir la misma cantidad en UOM comercial distintas
    (1 CASE = 10 UND); comparar la tarifa nominal por CASE contra la tarifa
    por UND elige al proveedor equivocado (#1481).
    """
    base_rate = comparison_line_base_rate(offer, line, company, comparison_date)
    quantity = Decimal(str(line.qty or 0))
    base_quantity = Decimal(str(line.qty_in_base_uom or 0))
    if quantity > 0 and base_quantity > 0:
        return (base_rate * quantity / base_quantity).quantize(Decimal("0.000000001"))
    return base_rate


def purchase_request_comparison_recommendations(
    purchase_request: PurchaseRequest,
    offers: Sequence[SupplierQuotation],
) -> list[dict[str, Any]]:
    """Build one lowest-price recommendation for every purchase-request line."""
    request_items = list(
        database.session.execute(
            database.select(PurchaseRequestItem)
            .where(PurchaseRequestItem.purchase_request_id == purchase_request.id)
            .order_by(PurchaseRequestItem.id)
        )
        .scalars()
        .all()
    )
    offer_items = {
        offer.id: list(
            database.session.execute(
                database.select(SupplierQuotationItem)
                .where(SupplierQuotationItem.supplier_quotation_id == offer.id)
                .order_by(SupplierQuotationItem.id)
            )
            .scalars()
            .all()
        )
        for offer in offers
    }
    occurrences: dict[tuple[str | None, ...], int] = {}
    rows: list[dict[str, Any]] = []
    for item in request_items:
        key = _request_item_key(item)
        occurrence = occurrences.get(key, 0)
        occurrences[key] = occurrence + 1
        required_qty = _line_coverage_qty(item)
        candidates: list[dict[str, Any]] = []
        base_currency = company_currency(purchase_request.company)
        for offer in offers:
            line = _request_item_offer_line(item, occurrence, offer_items, offer.id)
            offered_qty = _line_coverage_qty(line) if line else Decimal("0")
            if line is None or offered_qty < required_qty:
                continue
            tx_currency = offer.transaction_currency or base_currency
            conversion = comparison_line_conversion(
                offer,
                line,
                purchase_request.company,
                purchase_request.posting_date,
            )
            candidates.append(
                {
                    "offer": offer,
                    "line": line,
                    "rate": Decimal(str(line.rate or 0)),
                    "base_rate": conversion["base_rate"],
                    "transaction_currency": tx_currency,
                    "base_currency": base_currency,
                    "exchange_rate": conversion["exchange_rate"],
                    "exchange_rate_date": conversion["exchange_rate_date"],
                    "exchange_rate_source": conversion["exchange_rate_source"],
                }
            )
        candidates.sort(
            key=lambda candidate: (
                candidate["base_rate"],
                candidate["rate"],
                candidate["offer"].document_no or "",
                candidate["offer"].id,
            )
        )
        rows.append(
            {
                "item": item,
                "candidates": candidates,
                "by_offer": {candidate["offer"].id: candidate for candidate in candidates},
                "recommended": candidates[0] if candidates else None,
            }
        )
    return rows


def comparison_recommendations(comparison: PurchaseRequestComparison) -> list[dict[str, Any]]:
    """Build recommendations using the persisted comparison participants."""
    purchase_request = database.session.get(PurchaseRequest, comparison.purchase_request_id)
    if not purchase_request:
        raise ValueError(_("La Solicitud de Compra del comparativo no existe."))
    offers = supplier_quotations_for_comparison(comparison.id)
    if not offers:
        raise ValueError(_("El comparativo no tiene Cotizaciones de Proveedor vigentes."))
    return purchase_request_comparison_recommendations(purchase_request, offers)


def _comparison_draft_line(
    row: dict[str, Any],
    selections: Mapping[str, str | None],
    reasons: Mapping[str, str | None],
    comparison_id: str,
    user_id: str | None,
) -> tuple[PurchaseRequestComparisonLine, bool]:
    """Build one persisted selection line and report whether it overrides the recommendation."""
    item = row["item"]
    candidates = {candidate["offer"].id: candidate for candidate in row["candidates"]}
    selected_id = selections.get(item.id) or None
    selected = candidates.get(selected_id) if selected_id else None
    if selected_id and selected is None:
        raise ValueError(_("La oferta seleccionada no cubre la línea %(item)s.") % {"item": item.item_code})
    recommended = row["recommended"]
    manual_override = bool(selected and (not recommended or selected["offer"].id != recommended["offer"].id))
    selected_line = selected["line"] if selected else None
    recommended_line = recommended["line"] if recommended else None
    reason = (reasons.get(item.id) or "").strip() or None
    saved_line = PurchaseRequestComparisonLine(
        comparison_id=comparison_id,
        purchase_request_item_id=item.id,
        recommended_supplier_quotation_id=recommended["offer"].id if recommended else None,
        recommended_supplier_quotation_item_id=recommended_line.id if recommended_line else None,
        selected_supplier_quotation_id=selected["offer"].id if selected else None,
        selected_supplier_quotation_item_id=selected_line.id if selected_line else None,
        qty=item.qty if selected else None,
        rate=selected["rate"] if selected else None,
        amount=(
            quantize_currency_amount(Decimal(str(item.qty or 0)) * selected["rate"], selected["offer"].transaction_currency)
            if selected
            else None
        ),
        manual_override=manual_override,
        override_reason=reason,
        created_by=user_id,
    )
    return saved_line, manual_override


def save_purchase_request_comparison_draft(
    comparison: PurchaseRequestComparison,
    selections: Mapping[str, str | None],
    reasons: Mapping[str, str | None],
    user_id: str | None,
) -> list[PurchaseRequestComparisonLine]:
    """Save draft selections under the audited sourcing-link scope (#2438)."""
    with sourcing_link_transition(comparison):
        return _save_purchase_request_comparison_draft_impl(comparison, selections, reasons, user_id)


def _save_purchase_request_comparison_draft_impl(
    comparison: PurchaseRequestComparison,
    selections: Mapping[str, str | None],
    reasons: Mapping[str, str | None],
    user_id: str | None,
) -> list[PurchaseRequestComparisonLine]:
    """Save editable per-line selections without final authorization."""
    if comparison.status in {"finalized", "used"}:
        raise ValueError(_("El comparativo ya fue finalizado y no admite cambios."))
    rows = comparison_recommendations(comparison)
    database.session.query(PurchaseRequestComparisonLine).filter_by(comparison_id=comparison.id).delete(
        synchronize_session=False
    )
    saved_lines: list[PurchaseRequestComparisonLine] = []
    has_override = False
    for row in rows:
        saved_line, manual_override = _comparison_draft_line(row, selections, reasons, comparison.id, user_id)
        has_override = has_override or manual_override
        database.session.add(saved_line)
        saved_lines.append(saved_line)
    comparison.status = "pending_authorization" if has_override else "draft"
    comparison.modified_by = user_id
    database.session.flush()
    return saved_lines


def finalize_purchase_request_comparison(
    comparison: PurchaseRequestComparison,
    user_id: str | None,
    is_authorizer: bool,
) -> None:
    """Finalize under the audited sourcing-link scope (#2438)."""
    with sourcing_link_transition(comparison):
        _finalize_purchase_request_comparison_impl(comparison, user_id, is_authorizer)


def _finalize_purchase_request_comparison_impl(
    comparison: PurchaseRequestComparison,
    user_id: str | None,
    is_authorizer: bool,
) -> None:
    """Authorize and finalize every selected request line."""
    if not is_authorizer:
        raise ValueError(_("Solo un Gerente de Compras o Administrador puede autorizar el comparativo."))
    if comparison.status == "used":
        raise ValueError(_("El comparativo ya fue utilizado para crear Órdenes de Compra."))
    rows = comparison_recommendations(comparison)
    saved = {
        line.purchase_request_item_id: line
        for line in database.session.execute(
            database.select(PurchaseRequestComparisonLine).where(PurchaseRequestComparisonLine.comparison_id == comparison.id)
        )
        .scalars()
        .all()
    }
    selected_line_count = 0
    for row in rows:
        item = row["item"]
        line = saved.get(item.id)
        if not line or not line.selected_supplier_quotation_id:
            continue
        if line.selected_supplier_quotation_id not in row["by_offer"]:
            raise ValueError(_("La oferta seleccionada para la línea %(item)s ya no está vigente.") % {"item": item.item_code})
        if line.manual_override and not line.override_reason:
            raise ValueError(_("La línea %(item)s requiere justificar el cambio de recomendación.") % {"item": item.item_code})
        line.authorized_by = user_id
        selected_line_count += 1
    if selected_line_count == 0:
        raise ValueError(_("Debe seleccionar al menos una oferta para cerrar el comparativo."))
    now = utcnow()
    comparison.status = "finalized"
    comparison.authorized_by = user_id
    comparison.authorized_at = now
    comparison.finalized_by = user_id
    comparison.finalized_at = now
    comparison.modified_by = user_id
    database.session.flush()


def purchase_request_comparison_covered_item_ids(purchase_request: PurchaseRequest) -> set[str]:
    """Return request line ids closed by a finalized comparison and pending zero.

    Un comparativo finalizado solo acredita la cobertura cuando la línea ya no
    tiene cantidad pendiente de ordenar; finalizar el comparativo no sustituye
    la orden de compra real.
    """
    candidate_ids = set(
        database.session.execute(
            database.select(PurchaseRequestComparisonLine.purchase_request_item_id)
            .join(
                PurchaseRequestComparison,
                PurchaseRequestComparison.id == PurchaseRequestComparisonLine.comparison_id,
            )
            .join(
                SupplierQuotation,
                SupplierQuotation.id == PurchaseRequestComparisonLine.selected_supplier_quotation_id,
            )
            .where(
                PurchaseRequestComparison.purchase_request_id == purchase_request.id,
                PurchaseRequestComparison.status.in_(("finalized", "used")),
                PurchaseRequestComparisonLine.selected_supplier_quotation_id.is_not(None),
                # #1423: una oferta anulada no acredita cobertura aunque el
                # comparativo siga finalizado y conserve su ID seleccionado.
                SupplierQuotation.docstatus == 1,
            )
        )
        .scalars()
        .all()
    )
    return {
        item_id
        for item_id in candidate_ids
        if pending_qty(
            "purchase_request",
            purchase_request.id,
            item_id,
            "purchase_order",
            exclude_draft_targets=True,
        )
        <= 0
    }


def purchase_request_direct_order_item_ids(purchase_request: PurchaseRequest) -> set[str]:
    """Return request line ids ordered directly through an approved purchase order."""
    request_item_ids = list(
        database.session.execute(
            database.select(PurchaseRequestItem.id).where(PurchaseRequestItem.purchase_request_id == purchase_request.id)
        )
        .scalars()
        .all()
    )
    if not request_item_ids:
        return set()
    return set(
        database.session.execute(
            database.select(DocumentRelation.source_item_id)
            .join(PurchaseOrder, PurchaseOrder.id == DocumentRelation.target_id)
            .where(
                DocumentRelation.source_type == "purchase_request",
                DocumentRelation.source_id == purchase_request.id,
                DocumentRelation.source_item_id.in_(request_item_ids),
                DocumentRelation.target_type == "purchase_order",
                DocumentRelation.status == "active",
                PurchaseOrder.docstatus == 1,
            )
        )
        .scalars()
        .all()
    )


def purchase_request_line_closure_reasons(purchase_request: PurchaseRequest) -> dict[str, str]:
    """Return one human-readable closure reason per closable request line."""
    reasons: dict[str, str] = {}
    comparison_rows = database.session.execute(
        database.select(PurchaseRequestComparisonLine.purchase_request_item_id, PurchaseRequestComparison)
        .join(
            PurchaseRequestComparison,
            PurchaseRequestComparison.id == PurchaseRequestComparisonLine.comparison_id,
        )
        .join(
            SupplierQuotation,
            SupplierQuotation.id == PurchaseRequestComparisonLine.selected_supplier_quotation_id,
        )
        .where(
            PurchaseRequestComparison.purchase_request_id == purchase_request.id,
            PurchaseRequestComparison.status.in_(("finalized", "used")),
            PurchaseRequestComparisonLine.selected_supplier_quotation_id.is_not(None),
            SupplierQuotation.docstatus == 1,
        )
    ).all()
    for item_id, comparison in comparison_rows:
        if (
            pending_qty(
                "purchase_request",
                purchase_request.id,
                item_id,
                "purchase_order",
                exclude_draft_targets=True,
            )
            > 0
        ):
            continue
        label = comparison.document_no or comparison.id
        reasons.setdefault(
            item_id,
            _("Comparativo %(document)s finalizado con oferta seleccionada.") % {"document": label},
        )
    direct_rows = database.session.execute(
        database.select(DocumentRelation.source_item_id, PurchaseOrder)
        .join(PurchaseOrder, PurchaseOrder.id == DocumentRelation.target_id)
        .where(
            DocumentRelation.source_type == "purchase_request",
            DocumentRelation.source_id == purchase_request.id,
            DocumentRelation.target_type == "purchase_order",
            DocumentRelation.status == "active",
            PurchaseOrder.docstatus == 1,
        )
    ).all()
    for item_id, order in direct_rows:
        if (
            pending_qty(
                "purchase_request",
                purchase_request.id,
                item_id,
                "purchase_order",
                exclude_draft_targets=True,
            )
            > 0
        ):
            continue
        label = order.document_no or order.id
        reasons.setdefault(item_id, _("Orden de Compra directa %(document)s sin comparativo.") % {"document": label})
    return reasons


def purchase_request_is_ready_to_close(purchase_request: PurchaseRequest) -> bool:
    """Return whether every request line has zero pending quantity.

    A finalized comparison or a direct purchase order only closes a line when
    the line no longer has quantity pending to order. Partial orders and
    finalized comparisons without their generated order keep the request open.
    """
    request_item_ids = set(
        database.session.execute(
            database.select(PurchaseRequestItem.id).where(PurchaseRequestItem.purchase_request_id == purchase_request.id)
        )
        .scalars()
        .all()
    )
    if not request_item_ids:
        return False
    covered = purchase_request_comparison_covered_item_ids(purchase_request) | {
        item_id
        for item_id in purchase_request_direct_order_item_ids(purchase_request)
        if pending_qty(
            "purchase_request",
            purchase_request.id,
            item_id,
            "purchase_order",
            exclude_draft_targets=True,
        )
        <= 0
    }
    return request_item_ids.issubset(covered)


def _comparison_purchase_request_or_raise(comparison: PurchaseRequestComparison) -> PurchaseRequest:
    """Validate comparison state and return its purchase request."""
    if comparison.status != "finalized":
        raise ValueError(_("El comparativo debe estar finalizado antes de crear Órdenes de Compra."))
    existing = list(
        database.session.execute(
            database.select(PurchaseOrder).where(PurchaseOrder.purchase_request_comparison_id == comparison.id)
        )
        .scalars()
        .all()
    )
    if existing:
        raise ValueError(_("El comparativo ya tiene Órdenes de Compra generadas."))
    purchase_request = database.session.get(PurchaseRequest, comparison.purchase_request_id)
    if not purchase_request:
        raise ValueError(_("La Solicitud de Compra del comparativo no existe."))
    return purchase_request


def _comparison_selected_lines(comparison: PurchaseRequestComparison) -> list[PurchaseRequestComparisonLine]:
    """Load selected comparison lines in stable order."""
    return list(
        database.session.execute(
            database.select(PurchaseRequestComparisonLine)
            .where(
                PurchaseRequestComparisonLine.comparison_id == comparison.id,
                PurchaseRequestComparisonLine.selected_supplier_quotation_id.is_not(None),
            )
            .order_by(PurchaseRequestComparisonLine.purchase_request_item_id, PurchaseRequestComparisonLine.id)
        )
        .scalars()
        .all()
    )


def _validated_comparison_quotation(
    quotation: SupplierQuotation | None, comparison: PurchaseRequestComparison
) -> SupplierQuotation:
    """Validate a selected supplier quotation before order generation."""
    if not quotation:
        raise ValueError(_("Una cotización seleccionada ya no existe."))
    if quotation.company != comparison.company:
        raise ValueError(_("Una cotización seleccionada pertenece a otra compañía."))
    if quotation.docstatus != 1:
        raise ValueError(_("Una cotización seleccionada ya no está aprobada."))
    return quotation


def _group_comparison_lines(
    lines: list[PurchaseRequestComparisonLine], comparison: PurchaseRequestComparison
) -> tuple[dict[str, list[PurchaseRequestComparisonLine]], dict[str, SupplierQuotation]]:
    """Validate selected quotations and group lines by supplier."""
    grouped: dict[str, list[PurchaseRequestComparisonLine]] = {}
    quotations_by_group: dict[str, SupplierQuotation] = {}
    for line in lines:
        quotation = _validated_comparison_quotation(
            database.session.get(SupplierQuotation, line.selected_supplier_quotation_id), comparison
        )
        group_key = quotation.supplier_id or f"quotation:{quotation.id}"
        grouped.setdefault(group_key, []).append(line)
        quotations_by_group.setdefault(group_key, quotation)
    return grouped, quotations_by_group


def _comparison_flow_lines(
    selected_lines: list[PurchaseRequestComparisonLine], quotation: SupplierQuotation, comparison: PurchaseRequestComparison
) -> list[dict[str, Any]]:
    """Build document-flow lines while revalidating each selected quotation."""
    flow_lines = []
    for selected in selected_lines:
        selected_quotation = _validated_comparison_quotation(
            database.session.get(SupplierQuotation, selected.selected_supplier_quotation_id), comparison
        )
        if selected_quotation.transaction_currency != quotation.transaction_currency:
            raise ValueError(_("No se pueden combinar cotizaciones de un mismo proveedor con monedas distintas."))
        flow_lines.append(
            {
                "source_document_type": "supplier_quotation",
                "source_document_id": selected_quotation.id,
                "source_row_id": selected.selected_supplier_quotation_item_id,
                "qty": selected.qty,
            }
        )
    return flow_lines


def _populate_purchase_order_items(
    order: PurchaseOrder,
    result: dict[str, Any],
    selected_lines: list[PurchaseRequestComparisonLine],
    purchase_request: PurchaseRequest,
) -> tuple[Decimal, Decimal]:
    """Copy selected request-line data and create purchase-order relations."""
    total_qty = Decimal("0")
    total = Decimal("0")
    for index, selected in enumerate(selected_lines):
        request_item = database.session.get(PurchaseRequestItem, selected.purchase_request_item_id)
        target_item_id = result["lines"][index]["target_item_id"]
        order_item = database.session.get(PurchaseOrderItem, target_item_id)
        if not request_item or not order_item:
            raise ValueError(_("Una línea seleccionada ya no existe."))
        order_item.item_name = request_item.item_name or order_item.item_name
        order_item.description = request_item.description or order_item.description
        order_item.qty_in_base_uom = request_item.qty_in_base_uom
        order_item.warehouse = request_item.warehouse
        order_item.rate = selected.rate
        order_item.amount = quantize_currency_amount(selected.amount, order.transaction_currency)
        create_document_relation(
            source_type="purchase_request",
            source_id=purchase_request.id,
            source_item_id=request_item.id,
            target_type="purchase_order",
            target_id=order.id,
            target_item_id=order_item.id,
            qty=selected.qty,
            uom=order_item.uom,
            rate=selected.rate,
            amount=order_item.amount,
        )
        total_qty += Decimal(str(selected.qty or 0))
        total += Decimal(str(order_item.amount or 0))
    return total_qty, total


def _create_purchase_order_for_group(
    comparison: PurchaseRequestComparison,
    purchase_request: PurchaseRequest,
    quotation: SupplierQuotation,
    selected_lines: list[PurchaseRequestComparisonLine],
) -> PurchaseOrder:
    """Create and populate one purchase order for a supplier group."""
    result = create_target_document(
        {
            "target_document_type": "purchase_order",
            "company": comparison.company,
            "posting_date": purchase_request.posting_date,
            "supplier_id": quotation.supplier_id,
            "supplier_name": quotation.supplier_name,
            "lines": _comparison_flow_lines(selected_lines, quotation, comparison),
        },
        commit=False,
    )
    order = database.session.get(PurchaseOrder, result["target_id"])
    if not order:
        raise ValueError(_("No se pudo crear la Orden de Compra desde el framework documental."))
    from cacao_accounting.compras import _copy_logistics, _landed_cost_snapshot
    from cacao_accounting.logistics import ensure_compatible_logistics

    selected_quotations = [
        database.session.get(SupplierQuotation, selected.selected_supplier_quotation_id) for selected in selected_lines
    ]
    selected_quotations = [quotation for quotation in selected_quotations if quotation is not None]
    ensure_compatible_logistics(selected_quotations, terms_field="purchase_terms")
    selected_quotation = next(iter(selected_quotations), None)
    _copy_logistics(order, selected_quotation)
    order.landed_cost_estimates_json = _landed_cost_snapshot(source=selected_quotation)
    order.purchase_request_comparison_id = comparison.id
    order.transaction_currency = quotation.transaction_currency
    order.base_currency = company_currency(comparison.company)
    total_qty, total = _populate_purchase_order_items(order, result, selected_lines, purchase_request)
    order.total_qty = total_qty
    order.total = total
    order.net_total = total
    order.grand_total = total
    from cacao_accounting.compras import _purchase_exchange_rate

    exchange_rate = _purchase_exchange_rate(order.company, order.posting_date, order.transaction_currency)
    order.exchange_rate = exchange_rate
    order.base_total = quantize_currency_amount(total * exchange_rate, order.base_currency)
    order.base_grand_total = quantize_currency_amount(order.grand_total * exchange_rate, order.base_currency)
    for order_item in order.items:  # type: ignore[attr-defined]
        order_item.base_rate = quantize_base_rate(Decimal(str(order_item.rate or 0)) * exchange_rate)
        order_item.base_amount = quantize_currency_amount(
            Decimal(str(order_item.amount or 0)) * exchange_rate, order.base_currency
        )
    return order


def create_purchase_orders_from_comparison(
    comparison: PurchaseRequestComparison, user_id: str | None = None
) -> list[PurchaseOrder]:
    """Place orders under the audited sourcing-link scope (#2438)."""
    with sourcing_link_transition(comparison):
        return _create_purchase_orders_from_comparison_impl(comparison, user_id)


def _create_purchase_orders_from_comparison_impl(
    comparison: PurchaseRequestComparison, user_id: str | None = None
) -> list[PurchaseOrder]:
    """Create one draft purchase order per supplier from a finalized comparison."""
    lock_document_flow_document("purchase_request_comparison", str(comparison.id))
    locked_comparison = database.session.execute(
        database.select(PurchaseRequestComparison)
        .where(PurchaseRequestComparison.id == comparison.id)
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if locked_comparison is None:
        raise ValueError(_("El comparativo no existe."))
    comparison = locked_comparison
    purchase_request = _comparison_purchase_request_or_raise(comparison)
    lines = _comparison_selected_lines(comparison)
    grouped, quotations_by_group = _group_comparison_lines(lines, comparison)
    orders = [
        _create_purchase_order_for_group(comparison, purchase_request, quotations_by_group[group_key], selected_lines)
        for group_key, selected_lines in grouped.items()
    ]
    comparison.status = "used"
    comparison.used_at = utcnow()
    comparison.modified_by = user_id or comparison.finalized_by
    database.session.flush()
    return orders
