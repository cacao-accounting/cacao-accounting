# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2103: la paginación de series conserva el filtro de compañía."""

from __future__ import annotations

from html.parser import HTMLParser
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

from cacao_accounting.database import NamingSeries, database


class _LinkParser(HTMLParser):
    """Recopila los enlaces renderizados por el listado de series."""

    def __init__(self):
        super().__init__()
        self.hrefs: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "a":
            href = dict(attrs).get("href")
            if href:
                self.hrefs.append(href)


def test_siguiente_conserva_company_en_series(app, authenticated_client):
    """Con más de una página, el enlace siguiente mantiene `company`."""
    suffix = uuid4().hex[:8]
    with app.app_context():
        series = [
            NamingSeries(
                name=f"PAG-{suffix}-{index:02d}",
                entity_type="sales_invoice",
                company="cacao",
                prefix_template=f"PAG-{index}-",
                is_active=True,
                is_default=False,
            )
            for index in range(25)
        ]
        database.session.add_all(series)
        database.session.commit()
        series_ids = [row.id for row in series]

    try:
        response = authenticated_client().get("/accounting/naming-series/list?company=cacao")

        assert response.status_code == 200
        parser = _LinkParser()
        parser.feed(response.get_data(as_text=True))
        pagination_queries = [
            parse_qs(urlparse(href).query) for href in parser.hrefs if urlparse(href).path == "/accounting/naming-series/list"
        ]
        assert any(query.get("page") == ["2"] and query.get("company") == ["cacao"] for query in pagination_queries)
    finally:
        with app.app_context():
            for series_id in series_ids:
                row = database.session.get(NamingSeries, series_id)
                if row is not None:
                    database.session.delete(row)
            database.session.commit()
