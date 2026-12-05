# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1985: el responsable rechazado no inyecta código en el x-data de Alpine.

La ruta re-renderiza el formulario con el valor enviado; ese valor debe viajar
serializado como JSON y escapado para HTML, de modo que un cierre de cadena no
se convierta en una expresión ejecutable.
"""

from __future__ import annotations

import json
import re
from html.parser import HTMLParser

PAYLOAD = 'x"; alert(1); //'


class AlpineConfigParser(HTMLParser):
    """Collect the parsed Alpine configuration for the custodian selector."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.configurations: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        del tag
        attributes = dict(attrs)
        config = attributes.get("x-data")
        if config and 'name: "custodian_id"' in config and "initialValue:" in config:
            self.configurations.append(config)


def test_responsable_invalido_se_serializa_sin_romper_alpine(app, authenticated_client, entorno_contable):
    """El POST inválido conserva el texto pero no permite salir del literal."""
    del entorno_contable
    response = authenticated_client("admin").post(
        "/cash_management/petty-cash/new",
        data={
            "company": "cacao",
            "name": "Caja con payload",
            "currency": "NIO",
            "account_id": "",
            "custodian_id": PAYLOAD,
            "float_amount": "10",
            "is_active": "on",
        },
    )

    assert response.status_code == 200
    parser = AlpineConfigParser()
    parser.feed(response.get_data(as_text=True))

    assert len(parser.configurations) == 1
    match = re.search(r'initialValue:\s*("(?:\\.|[^"\\])*")', parser.configurations[0])
    assert match is not None
    assert json.loads(match.group(1)) == PAYLOAD
