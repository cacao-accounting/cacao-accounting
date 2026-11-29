# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1430: una adjudicación solo se persiste si selecciona líneas reales de la RFQ."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest

from cacao_accounting.compras import purchase_sourcing_service
from cacao_accounting.compras.purchase_sourcing_service import PurchaseSourcingError, create_purchase_quotation_award
from cacao_accounting.database import (
    CompanyParty,
    Party,
    PurchaseQuotation,
    PurchaseQuotationAward,
    PurchaseQuotationAwardItem,
    PurchaseQuotationItem,
    SupplierQuotation,
    SupplierQuotationItem,
    database,
)

FECHA = date(2026, 5, 15)


@pytest.fixture
def adjudicacion(entorno_contable_aislado, monkeypatch):
    """RFQ con una línea real y una oferta que la cubre, con mínimo de una oferta."""
    app = entorno_contable_aislado.app
    monkeypatch.setattr(
        purchase_sourcing_service,
        "get_purchase_sourcing_config",
        lambda: SimpleNamespace(minimum_offers=1),
    )
    sufijo = uuid4().hex[:6]
    with app.app_context():
        supplier = Party(code=f"PRV-{sufijo}", name="Proveedor 1430", is_supplier=True, is_active=True)
        database.session.add(supplier)
        database.session.flush()
        database.session.add(CompanyParty(company="cacao", party_id=supplier.id, is_active=True))
        rfq = PurchaseQuotation(
            company="cacao",
            posting_date=FECHA,
            docstatus=1,
            document_no=f"RFQ-{sufijo}",
            transaction_currency="NIO",
            base_currency="NIO",
        )
        database.session.add(rfq)
        database.session.flush()
        line = PurchaseQuotationItem(
            purchase_quotation_id=rfq.id,
            item_code="ART01",
            item_name="Artículo",
            qty=Decimal("10"),
            qty_in_base_uom=Decimal("10"),
            uom="UND",
            rate=Decimal("10"),
            amount=Decimal("100"),
        )
        offer = SupplierQuotation(
            company="cacao",
            posting_date=FECHA,
            docstatus=1,
            document_no=f"OFR-{sufijo}",
            supplier_id=supplier.id,
            supplier_name="Proveedor 1430",
            purchase_quotation_id=rfq.id,
            transaction_currency="NIO",
            base_currency="NIO",
        )
        database.session.add_all([line, offer])
        database.session.flush()
        offer_line = SupplierQuotationItem(
            supplier_quotation_id=offer.id,
            item_code="ART01",
            item_name="Artículo",
            qty=Decimal("10"),
            qty_in_base_uom=Decimal("10"),
            uom="UND",
            rate=Decimal("10"),
            amount=Decimal("100"),
        )
        database.session.add(offer_line)
        database.session.commit()
        yield app, rfq, line.id, offer.id


def _awards():
    """Devuelve las adjudicaciones y sus líneas persistentes."""
    awards = database.session.execute(database.select(PurchaseQuotationAward)).scalars().all()
    items = database.session.execute(database.select(PurchaseQuotationAwardItem)).scalars().all()
    return awards, items


def test_clave_de_linea_ajena_se_rechaza_sin_adjudicacion(adjudicacion):
    """Una clave obsoleta o forjada no deja un award finalizado sin líneas."""
    app, rfq, _line_id, offer_id = adjudicacion
    with app.app_context():
        with pytest.raises(PurchaseSourcingError, match="ya no existe"):
            create_purchase_quotation_award(rfq, {"stale-or-forged-item-id": offer_id}, None)
        database.session.rollback()

        awards, items = _awards()
        assert awards == []
        assert items == []


def test_seleccion_sin_oferta_no_crea_adjudicacion(adjudicacion):
    """Una selección vacía tampoco alcanza a crear la adjudicación."""
    app, rfq, line_id, _offer_id = adjudicacion
    with app.app_context():
        with pytest.raises(PurchaseSourcingError, match="al menos una línea"):
            create_purchase_quotation_award(rfq, {line_id: ""}, None)
        database.session.rollback()

        awards, items = _awards()
        assert awards == []
        assert items == []


def test_seleccion_valida_crea_adjudicacion_con_su_linea(adjudicacion):
    """La guarda no bloquea la adjudicación correcta."""
    app, rfq, line_id, offer_id = adjudicacion
    with app.app_context():
        award = create_purchase_quotation_award(rfq, {line_id: offer_id}, None)
        database.session.commit()

        awards, items = _awards()
        assert len(awards) == 1
        assert awards[0].id == award.id
        assert len(items) == 1
        assert items[0].purchase_quotation_item_id == line_id
