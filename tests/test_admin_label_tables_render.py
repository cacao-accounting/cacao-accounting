# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2065 y #2067: las tablas administrativas no exponen valores técnicos.

Las regresiones renderizan las plantillas reales con instancias transitorias del
modelo. No escriben en los catálogos compartidos de la suite —el defecto original
de estas pruebas— porque el comportamiento bajo revisión es la presentación, no
la persistencia.
"""

from __future__ import annotations

from decimal import Decimal
from html.parser import HTMLParser

from flask import render_template

from cacao_accounting.database import LedgerMappingRule, PriceList, PurchaseMatchingConfig, SalesMatchingConfig


class _FirstTableParser(HTMLParser):
    """Extract visible cell text from the first rendered results table."""

    def __init__(self) -> None:
        super().__init__()
        self.rows: list[list[str]] = []
        self.has_table = False
        self._in_table = False
        self._table_depth = 0
        self._row: list[str] | None = None
        self._cell: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        del attrs
        if tag == "table":
            if not self.has_table:
                self.has_table = True
                self._in_table = True
            if self._in_table:
                self._table_depth += 1
        elif self._in_table and tag == "tr":
            self._row = []
        elif self._in_table and tag in {"th", "td"} and self._row is not None:
            self._cell = []

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._cell.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag in {"th", "td"} and self._cell is not None and self._row is not None:
            self._row.append(" ".join("".join(self._cell).split()))
            self._cell = None
        elif tag == "tr" and self._row is not None:
            self.rows.append(self._row)
            self._row = None
        elif tag == "table" and self._in_table:
            self._table_depth -= 1
            if self._table_depth == 0:
                self._in_table = False


def _filas(html: str) -> list[list[str]]:
    """Return the first results table's data rows as visible cell text."""
    parser = _FirstTableParser()
    parser.feed(html)
    assert parser.has_table and parser.rows, "No se encontró una tabla con filas en el HTML renderizado."
    return parser.rows[1:]


def _nombre_fila(fila: list[str]) -> str:
    """Return the row's visible first cell, used as its business label."""
    return fila[0]


def test_ledger_mapping_renderiza_estado_localizado(app):
    """La columna Estado muestra Activo/Inactivo y nunca True/False."""
    reglas = [
        LedgerMappingRule(
            id="regla-activa", source_book="DEFAULT_BOOK", target_book="NIIF", rule_description="Activa", is_active=True
        ),
        LedgerMappingRule(
            id="regla-inactiva", source_book="DEFAULT_BOOK", target_book="NIIF", rule_description="Inactiva", is_active=False
        ),
    ]

    with app.test_request_context("/settings/ledger-mapping-rules"):
        html = render_template("admin/ledger_mapping_rules.html", rules=reglas, books=[], accounts=[])

    filas = _filas(html)
    assert len(filas) == 2
    assert "Activo" in filas[0] and "Inactivo" not in filas[0]
    assert "Desactivar" in filas[0]
    assert "Inactivo" in filas[1] and ">Activo<" not in filas[1]
    assert "Desactivar" not in filas[1]


def test_price_lists_renderiza_booleanos_localizados(app):
    """Las columnas Compra, Venta y Predeterminada usan Sí/No."""
    listas = [
        PriceList(
            id="price-buy",
            name="Lista compra",
            company="cacao",
            currency="NIO",
            is_buying=True,
            is_selling=False,
            is_default=True,
        ),
        PriceList(
            id="price-sale",
            name="Lista venta",
            company="cacao",
            currency="NIO",
            is_buying=False,
            is_selling=True,
            is_default=False,
        ),
    ]

    with app.test_request_context("/settings/price-lists"):
        html = render_template("admin/price_lists.html", price_lists=listas, titulo="Listas de Precios")

    filas = {_nombre_fila(fila): fila for fila in _filas(html)}
    assert filas["Lista compra"][3:6] == ["Sí", "No", "Sí"]
    assert filas["Lista venta"][3:6] == ["No", "Sí", "No"]


def test_compra_renderiza_tipos_de_tolerancia_localizados(app):
    """La tabla de compras traduce percentage/absolute a % y Absoluto."""
    configuraciones = [
        PurchaseMatchingConfig(
            company="cacao",
            matching_type="3-way",
            price_tolerance_type="percentage",
            price_tolerance_value=Decimal("5"),
            qty_tolerance_type="absolute",
            qty_tolerance_value=Decimal("2"),
        )
    ]

    with app.test_request_context("/settings/purchase-reconciliation"):
        html = render_template(
            "admin/purchase_reconciliation_config.html",
            companies=[],
            selected_company="",
            selected_config=None,
            selected_advances=False,
            configs=configuraciones,
            advance_settings={},
            titulo="Conciliación de Compras",
        )

    fila = _filas(html)[0]
    assert "5 %" in fila
    assert "2 Absoluto" in fila
    assert not any(valor in {"percentage", "absolute"} for valor in fila)


def test_venta_renderiza_tipos_de_tolerancia_localizados(app):
    """La tabla de ventas traduce percentage/absolute a % y Absoluto."""
    configuraciones = [
        SalesMatchingConfig(
            company="cacao",
            matching_type="3-way",
            price_tolerance_type="absolute",
            price_tolerance_value=Decimal("7"),
            require_sales_order=True,
            allow_price_difference=False,
        )
    ]

    with app.test_request_context("/settings/sales-matching"):
        html = render_template(
            "admin/sales_matching_config.html",
            companies=[],
            selected_company="",
            selected_config=None,
            configs=configuraciones,
            titulo="Conciliación de Ventas",
        )

    fila = _filas(html)[0]
    assert "7 Absoluto" in fila
    assert not any(valor in {"percentage", "absolute"} for valor in fila)
