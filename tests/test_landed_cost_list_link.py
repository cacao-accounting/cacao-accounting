# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2147: el listado de costos enlaza al detalle del documento."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from html.parser import HTMLParser
from uuid import uuid4

import pytest

from cacao_accounting.database import ImportLandedCost, PurchaseInvoice, database


class _DocumentLinks(HTMLParser):
    """Collect visible anchor labels and their destinations from the list page."""

    def __init__(self) -> None:
        super().__init__()
        self.links: list[tuple[str, str]] = []
        self._href: str | None = None
        self._label: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Start collecting one document link."""
        if tag == "a":
            self._href = dict(attrs).get("href")
            self._label = []

    def handle_data(self, data: str) -> None:
        """Collect the visible label while inside a link."""
        if self._href:
            self._label.append(data)

    def handle_endtag(self, tag: str) -> None:
        """Save one complete anchor."""
        if tag == "a" and self._href:
            self.links.append((self._href, "".join(self._label).strip()))
            self._href = None


@pytest.mark.usefixtures("entorno_contable")
def test_listado_de_costos_enlaza_al_detalle(app, authenticated_client):
    """Cada fila expone el endpoint de detalle con su identificador."""
    suffix = uuid4().hex[:6]
    with app.app_context():
        invoice = PurchaseInvoice(
            company="cacao",
            document_type="purchase_invoice",
            document_no=f"PI-LC-{suffix}",
            posting_date=date(2026, 5, 15),
            docstatus=1,
        )
        database.session.add(invoice)
        database.session.flush()
        cost = ImportLandedCost(
            company="cacao",
            purchase_invoice_id=invoice.id,
            document_no=f"LC-{suffix}",
            posting_date=date(2026, 5, 15),
            docstatus=1,
            grand_total=Decimal("10"),
        )
        database.session.add(cost)
        database.session.commit()
        cost_id = cost.id
        document_no = cost.document_no

    response = authenticated_client().get("/buying/import-landed-cost/list")

    assert response.status_code == 200
    links = _DocumentLinks()
    links.feed(response.get_data(as_text=True))
    assert (f"/buying/import-landed-cost/{cost_id}", document_no) in links.links
