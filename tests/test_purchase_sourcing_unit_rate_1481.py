# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1481: la adjudicación compara tarifas por unidad base.

Dos ofertas pueden cubrir la misma cantidad con UOM comerciales distintas. La
tarifa debe normalizarse por unidad base para elegir la más barata, y la
adjudicación conserva la UOM e importes de la oferta.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import select

from cacao_accounting.compras.purchase_sourcing_service import (
    PurchaseSourcingError,
    _award_qty_in_supplier_uom,
    create_purchase_quotation_award,
)
from cacao_accounting.compras.routes import _rfq_offer_base_rates
from cacao_accounting.database import (
    Item,
    Party,
    PurchaseQuotation,
    PurchaseQuotationAwardItem,
    PurchaseQuotationItem,
    SupplierQuotation,
    SupplierQuotationItem,
    UOM,
    User,
    database,
)


def _uom(code: str, name: str) -> UOM:
    uom = database.session.execute(select(UOM).filter_by(code=code)).scalar_one_or_none()
    if uom is None:
        uom = UOM(code=code, name=name, is_active=True)
        database.session.add(uom)
        database.session.flush()
    return uom


def _escenario() -> tuple[PurchaseQuotation, PurchaseQuotationItem, str, str]:
    """RFQ de 10 UND y dos ofertas equivalentes en UOM distintas."""
    suffix = uuid4().hex[:6]
    supplier = database.session.execute(select(Party).filter_by(code="PRV001")).scalar_one()
    item = database.session.execute(select(Item).filter_by(code="ART01")).scalar_one()
    base_uom = _uom("UND", "Unidad")
    case_uom = _uom("CASE", "Caja")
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
    rfq_item = PurchaseQuotationItem(
        purchase_quotation_id=rfq.id,
        item_code=item.code,
        qty=Decimal("10"),
        qty_in_base_uom=Decimal("10"),
        uom=base_uom.code,
        rate=Decimal("0"),
        amount=Decimal("0"),
    )
    database.session.add(rfq_item)
    database.session.flush()

    offers = {}
    for supplier_name, document_no in (("Proveedor A", f"SQ-A-{suffix}"), ("Proveedor B", f"SQ-B-{suffix}")):
        offer = SupplierQuotation(
            company="cacao",
            supplier_id=supplier.id,
            supplier_name=supplier_name,
            purchase_quotation_id=rfq.id,
            posting_date=date(2026, 5, 11),
            docstatus=1,
            transaction_currency="NIO",
            document_no=document_no,
        )
        database.session.add(offer)
        database.session.flush()
        offers[document_no] = offer.id
    case_line = SupplierQuotationItem(
        supplier_quotation_id=offers[f"SQ-A-{suffix}"],
        item_code=item.code,
        qty=Decimal("1"),
        qty_in_base_uom=Decimal("10"),
        uom=case_uom.code,
        rate=Decimal("100"),
        amount=Decimal("100"),
    )
    unit_line = SupplierQuotationItem(
        supplier_quotation_id=offers[f"SQ-B-{suffix}"],
        item_code=item.code,
        qty=Decimal("10"),
        qty_in_base_uom=Decimal("10"),
        uom=base_uom.code,
        rate=Decimal("20"),
        amount=Decimal("200"),
    )
    database.session.add_all([case_line, unit_line])
    database.session.flush()
    return rfq, rfq_item, offers[f"SQ-A-{suffix}"], offers[f"SQ-B-{suffix}"]


def test_tarifa_normalizada_por_uom_no_marca_override(entorno_contable_aislado):
    """1 CASE a 100 (10/UND) es más barato que 1 UND a 20; no exige motivo."""
    with entorno_contable_aislado.app.app_context():
        rfq, rfq_item, offer_a, offer_b = _escenario()
        admin_id = database.session.execute(select(User.id).filter_by(user="admin")).scalar_one()

        award = create_purchase_quotation_award(
            rfq,
            {rfq_item.id: offer_a},
            user_id=admin_id,
        )
        database.session.flush()
        awarded = database.session.execute(select(PurchaseQuotationAwardItem).filter_by(award_id=award.id)).scalar_one()

        first = database.session.execute(select(SupplierQuotationItem).filter_by(supplier_quotation_id=offer_a)).scalar_one()
        second = database.session.execute(select(SupplierQuotationItem).filter_by(supplier_quotation_id=offer_b)).scalar_one()
        rates = _rfq_offer_base_rates(
            rfq,
            [database.session.get(SupplierQuotation, offer_a), database.session.get(SupplierQuotation, offer_b)],
            [rfq_item],
            {
                offer_a: {rfq_item.id: first},
                offer_b: {rfq_item.id: second},
            },
        )

    assert awarded.qty == Decimal("1.000000000")
    assert awarded.rate == Decimal("100.0000")
    assert awarded.amount == Decimal("100.0000")
    assert rates[offer_a][rfq_item.id] == Decimal("10.000000000")
    assert rates[offer_b][rfq_item.id] == Decimal("20.000000000")


def test_oferta_sin_snapshot_base_se_rechaza(entorno_contable_aislado):
    """No se adjudica una oferta sin cantidad base persistida."""
    with entorno_contable_aislado.app.app_context():
        _rfq, rfq_item, offer_a, _offer_b = _escenario()
        line = database.session.execute(select(SupplierQuotationItem).filter_by(supplier_quotation_id=offer_a)).scalar_one()
        line.qty_in_base_uom = None
        database.session.commit()

        with pytest.raises(PurchaseSourcingError, match="cantidad base"):
            _award_qty_in_supplier_uom(rfq_item, line)
