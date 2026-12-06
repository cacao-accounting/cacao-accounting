# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2027: el breadcrumb del listado de bancos usa un nombre accesible real.

``banco_lista.html`` debe anunciar la navegación con
``aria-label="Ruta de navegación"`` en lugar del valor genérico en inglés
``aria-label="breadcrumb"``.
"""

from __future__ import annotations

from html.parser import HTMLParser


class _BreadcrumbParser(HTMLParser):
    """Collect accessible names and breadcrumb lists from navigation landmarks."""

    def __init__(self) -> None:
        super().__init__()
        self.breadcrumb_navigation_names: list[str | None] = []
        self._navigation_name: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if tag == "nav":
            self._navigation_name = attributes.get("aria-label")
        elif tag == "ol" and self._navigation_name is not None:
            classes = (attributes.get("class") or "").split()
            if "breadcrumb" in classes:
                self.breadcrumb_navigation_names.append(self._navigation_name)

    def handle_endtag(self, tag: str) -> None:
        if tag == "nav":
            self._navigation_name = None


def test_banco_lista_nombra_la_ruta_de_navegacion(authenticated_client):
    """El landmark accesible nombra la ruta y contiene su lista de navegación."""
    respuesta = authenticated_client().get("/cash_management/bank/list")

    assert respuesta.status_code == 200
    parser = _BreadcrumbParser()
    parser.feed(respuesta.get_data(as_text=True))

    assert "breadcrumb" not in parser.breadcrumb_navigation_names, "El breadcrumb no debe usar un nombre genérico en inglés."
    assert "Ruta de navegación" in parser.breadcrumb_navigation_names
