# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1935: los enlaces a secciones de terceros apuntan a anclas existentes."""

from __future__ import annotations

from html.parser import HTMLParser

from cacao_accounting.database import Party, database


class _FragmentLinks(HTMLParser):
    """Collect rendered IDs and fragment destinations for a public page response."""

    def __init__(self):
        super().__init__()
        self.ids = set()
        self.fragments = set()

    def handle_starttag(self, tag, attrs):
        """Record IDs and in-page link destinations from an HTML start tag."""
        attributes = dict(attrs)
        if element_id := attributes.get("id"):
            self.ids.add(element_id)
        href = attributes.get("href", "")
        if href.startswith("#"):
            self.fragments.add(href[1:])


def test_detalle_renderiza_destinos_de_enlaces_y_menus_no_enlazan_ancla_rota(app, authenticated_client, entorno_contable):
    """Rendered contact links resolve, and navigation avoids the removed anchor."""
    del entorno_contable
    with app.app_context():
        customer_id = database.session.execute(database.select(Party.id).filter_by(code="CLI001")).scalar_one()

    cliente = authenticated_client("admin")
    detalle = cliente.get(f"/sales/customer/{customer_id}")

    assert detalle.status_code == 200
    cuerpo_detalle = detalle.get_data(as_text=True)
    detalle_links = _FragmentLinks()
    detalle_links.feed(cuerpo_detalle)
    required_anchors = {"party-contacts", "party-addresses"}
    assert required_anchors <= detalle_links.ids
    assert required_anchors <= detalle_links.fragments
    assert detalle_links.fragments <= detalle_links.ids

    for menu in ("/sales/", "/buying/"):
        response = cliente.get(menu)
        assert response.status_code == 200, menu
        menu_links = _FragmentLinks()
        menu_links.feed(response.get_data(as_text=True))
        assert "contactos-direcciones" not in menu_links.fragments, menu
