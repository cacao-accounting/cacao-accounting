# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1482: el comparativo respeta la relación de línea RFQ → cotización.

Si el mismo artículo aparece en varias líneas del RFQ, la relación
documental explícita decide qué línea cotizada corresponde; la coincidencia
por ocurrencia queda solo como respaldo.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import select

from cacao_accounting.compras.purchase_sourcing_service import offer_line_for_item
from cacao_accounting.database import (
    DocumentRelation,
    Item,
    Party,
    PurchaseQuotation,
    PurchaseQuotationItem,
    SupplierQuotation,
    SupplierQuotationItem,
    UOM,
    database,
)


def _escenario(*, con_relacion: bool) -> tuple[str, PurchaseQuotationItem, PurchaseQuotationItem]:
    """RFQ con dos líneas del mismo artículo y una o dos líneas cotizadas."""
    suffix = uuid4().hex[:6]
    supplier = database.session.execute(select(Party).filter_by(code="PRV001")).scalar_one()
    item = database.session.execute(select(Item).filter_by(code="ART01")).scalar_one()
    uom = database.session.execute(select(UOM).filter_by(code="UND")).scalar_one()
    rfq = PurchaseQuotation(
        company="cacao",
        supplier_id=supplier.id,
        supplier_name=supplier.name,
        posting_date=date(2026, 5, 10),
        docstatus=1,
        transaction_currency="NIO",
        document_no=f"RFQ-{suffix}",
    )
    database.session.add(rfq)
    database.session.flush()
    first = PurchaseQuotationItem(
        purchase_quotation_id=rfq.id,
        item_code=item.code,
        qty=Decimal("5"),
        uom=uom.code,
        qty_in_base_uom=Decimal("5"),
    )
    second = PurchaseQuotationItem(
        purchase_quotation_id=rfq.id,
        item_code=item.code,
        qty=Decimal("7"),
        uom=uom.code,
        qty_in_base_uom=Decimal("7"),
    )
    database.session.add_all([first, second])
    database.session.flush()

    quotation = SupplierQuotation(
        company="cacao",
        supplier_id=supplier.id,
        supplier_name=supplier.name,
        purchase_quotation_id=rfq.id,
        posting_date=date(2026, 5, 11),
        docstatus=1,
        transaction_currency="NIO",
        document_no=f"SQ-{suffix}",
    )
    database.session.add(quotation)
    database.session.flush()
    if con_relacion:
        offer = SupplierQuotationItem(
            supplier_quotation_id=quotation.id,
            item_code=item.code,
            qty=Decimal("7"),
            uom=uom.code,
            qty_in_base_uom=Decimal("7"),
            rate=Decimal("10"),
        )
        database.session.add(offer)
        database.session.flush()
        database.session.add(
            DocumentRelation(
                company="cacao",
                source_type="purchase_quotation",
                source_id=str(rfq.id),
                source_item_id=str(second.id),
                target_type="supplier_quotation",
                target_id=str(quotation.id),
                target_item_id=str(offer.id),
                qty=Decimal("7"),
                relation_type="quotation",
                status="active",
            )
        )
    else:
        database.session.add_all(
            [
                SupplierQuotationItem(
                    supplier_quotation_id=quotation.id,
                    item_code=item.code,
                    qty=Decimal("5"),
                    uom=uom.code,
                    qty_in_base_uom=Decimal("5"),
                    rate=Decimal("11"),
                ),
                SupplierQuotationItem(
                    supplier_quotation_id=quotation.id,
                    item_code=item.code,
                    qty=Decimal("7"),
                    uom=uom.code,
                    qty_in_base_uom=Decimal("7"),
                    rate=Decimal("10"),
                ),
            ]
        )
    database.session.commit()
    return quotation.id, first, second


def test_relacion_explicita_gana_a_la_ocurrencia(entorno_contable_aislado):
    """La oferta enlazada a la segunda línea no se asigna a la primera."""
    with entorno_contable_aislado.app.app_context():
        quotation_id, first, second = _escenario(con_relacion=True)
        relation_target = database.session.execute(
            select(DocumentRelation.target_item_id).filter_by(source_item_id=str(second.id))
        ).scalar_one()

        first_line = offer_line_for_item(quotation_id, first, [first, second])
        second_line = offer_line_for_item(quotation_id, second, [first, second])

    assert first_line is None
    assert second_line is not None
    assert second_line.id == relation_target


def test_sin_relacion_conserva_la_ocurrencia(entorno_contable_aislado):
    """Sin relación explícita se mantiene el emparejamiento por ocurrencia."""
    with entorno_contable_aislado.app.app_context():
        quotation_id, first, second = _escenario(con_relacion=False)

        first_line = offer_line_for_item(quotation_id, first, [first, second])
        second_line = offer_line_for_item(quotation_id, second, [first, second])

    assert first_line is not None
    assert second_line is not None
    assert first_line.qty == Decimal("5.000000000")
    assert second_line.qty == Decimal("7.000000000")


def test_oferta_de_ronda_anterior_no_se_adjudica(entorno_contable_aislado):
    """La adjudicación solo acepta ofertas de la ronda vigente, no de rondas cerradas."""
    import pytest

    from cacao_accounting.compras.purchase_sourcing_service import PurchaseSourcingError, validate_award_request
    from cacao_accounting.database import PurchaseNegotiationRound

    with entorno_contable_aislado.app.app_context():
        suffix = uuid4().hex[:6]
        supplier = database.session.execute(select(Party).filter_by(code="PRV001")).scalar_one()
        item = database.session.execute(select(Item).filter_by(code="ART01")).scalar_one()
        uom = database.session.execute(select(UOM).filter_by(code="UND")).scalar_one()
        rfq = PurchaseQuotation(
            company="cacao",
            supplier_id=supplier.id,
            supplier_name=supplier.name,
            posting_date=date(2026, 5, 10),
            docstatus=1,
            transaction_currency="NIO",
            document_no=f"RFQ-RONDA-{suffix}",
        )
        database.session.add(rfq)
        database.session.flush()
        rfq_item = PurchaseQuotationItem(
            purchase_quotation_id=rfq.id,
            item_code=item.code,
            qty=Decimal("5"),
            uom=uom.code,
            qty_in_base_uom=Decimal("5"),
        )
        database.session.add(rfq_item)
        database.session.flush()
        old_round = PurchaseNegotiationRound(purchase_quotation_id=rfq.id, round_number=1, status="closed", created_by=None)
        current_round = PurchaseNegotiationRound(purchase_quotation_id=rfq.id, round_number=2, status="open", created_by=None)
        database.session.add_all([old_round, current_round])
        database.session.flush()

        def _quotation(round_id: str, number: str, rate: str) -> SupplierQuotation:
            quotation = SupplierQuotation(
                company="cacao",
                supplier_id=supplier.id,
                supplier_name=supplier.name,
                purchase_quotation_id=rfq.id,
                negotiation_round_id=round_id,
                posting_date=date(2026, 5, 11),
                docstatus=1,
                transaction_currency="NIO",
                document_no=number,
            )
            database.session.add(quotation)
            database.session.flush()
            database.session.add(
                SupplierQuotationItem(
                    supplier_quotation_id=quotation.id,
                    item_code=item.code,
                    qty=Decimal("5"),
                    uom=uom.code,
                    qty_in_base_uom=Decimal("5"),
                    rate=Decimal(rate),
                )
            )
            database.session.flush()
            return quotation

        old_quotation = _quotation(old_round.id, f"SQ-OLD-{suffix}", "10")
        _quotation(current_round.id, f"SQ-NEW-{suffix}", "12")
        _quotation(current_round.id, f"SQ-NEW2-{suffix}", "13")
        database.session.commit()

        with pytest.raises(PurchaseSourcingError, match="no cubre"):
            validate_award_request(rfq, {rfq_item.id: old_quotation.id}, user_id=None, reason=None)
