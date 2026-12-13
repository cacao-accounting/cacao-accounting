# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Los atributos x-data de la plantilla recurrente llegan completos al HTML (#2615).

``x-data`` se declara con comilla simple para delimitar el atributo. Una cadena
vacía escrita con comilla simple dentro de la expresión cierra el atributo antes
de tiempo: Alpine recibe ``smartSelect({ ... = `` y todo el componente queda sin
scope. Este módulo valida el HTML renderizado, no el texto de la plantilla.
"""

from __future__ import annotations

from html.parser import HTMLParser


class _SmartSelectAttributeParser(HTMLParser):
    """Recolecta el valor efectivo de cada atributo ``x-data`` de ``smartSelect``."""

    def __init__(self) -> None:
        """Inicializa el parser con la lista de expresiones encontradas."""
        super().__init__(convert_charrefs=True)
        self.expressions: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Registra el valor que el navegador entrega a Alpine para cada selector."""
        for name, value in attrs:
            if name == "x-data" and value and value.lstrip().startswith("smartSelect("):
                self.expressions.append(value)


def test_recurring_journal_smart_select_attributes_are_complete(authenticated_client):
    """Cada x-data de smartSelect conserva su expresión completa tras el parseo HTML."""
    response = authenticated_client().get("/accounting/journal/recurring/new")

    assert response.status_code == 200
    parser = _SmartSelectAttributeParser()
    parser.feed(response.get_data(as_text=True))

    assert len(parser.expressions) == 8
    for expression in parser.expressions:
        assert expression.rstrip().endswith("})"), expression
        assert expression.count("(") == expression.count(")"), expression

    company_clear = [expr for expr in parser.expressions if "loadBooks" in expr]
    assert company_clear, "La compañía debe limpiar los libros al borrar la selección."
    assert 'header.company = ""; loadBooks("");' in company_clear[0]
