# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2037: el comparativo de pronósticos etiqueta zonas y estados sin códigos crudos.

``cash_forecast_comparar.html`` define ``zone_labels`` y
``forecast_status_labels`` con gettext y respaldo ``.get(x, x)``. La página
nunca debe mostrar los códigos internos "Current"/"Projected" ni los estados
"Draft"/"Approved" sin traducir.
"""

from __future__ import annotations

import os
from html.parser import HTMLParser
from urllib.parse import urlsplit
from uuid import uuid4

import pytest
from sqlalchemy import inspect

ETIQUETAS_ZONA_TRADUCIDAS = {"Real", "Actual", "Proyectado"}

# Proyección manual del escenario base y del comparado. Debe quedar después de
# ``PRONOSTICO_HOY`` (conftest), el «hoy» que instala ``reloj_pronostico``, para
# que la entrada caiga en un período proyectado y no se descarte como devengada.
FECHA_PROYECCION = "2026-12-15"


class _ComparisonContentParser(HTMLParser):
    """Read visible page text and table cells without relying on CSS classes."""

    def __init__(self) -> None:
        super().__init__()
        self.visible_text: list[str] = []
        self.table_rows: list[list[str]] = []
        self._row: list[str] | None = None
        self._cell: list[str] | None = None
        self._inside_script_or_style = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style"}:
            self._inside_script_or_style = True
        elif tag == "tr":
            self._row = []
        elif tag in {"th", "td"} and self._row is not None:
            self._cell = []

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style"}:
            self._inside_script_or_style = False
        elif tag in {"th", "td"} and self._row is not None and self._cell is not None:
            self._row.append(" ".join(self._cell).strip())
            self._cell = None
        elif tag == "tr" and self._row is not None:
            if self._row:
                self.table_rows.append(self._row)
            self._row = None

    def handle_data(self, data: str) -> None:
        text = " ".join(data.split())
        if not text or self._inside_script_or_style:
            return
        self.visible_text.append(text)
        if self._cell is not None:
            self._cell.append(text)


def _crear_pronostico(cliente, version: str) -> str:
    """Crea un pronóstico por la ruta real y devuelve su identificador."""
    respuesta = cliente.post(
        "/cash_management/cash-forecast/new",
        data={
            "company": "cacao",
            "version": version,
            "description": f"Escenario {version}",
            "fiscal_year_id": "FY2026",
            "periodicity": "monthly",
        },
    )
    assert respuesta.status_code in (302, 303), "La creación del pronóstico debe redirigir al detalle."
    ruta = urlsplit(respuesta.headers["Location"]).path
    return ruta.rsplit("/", 1)[-1]


def _agregar_entrada(cliente, forecast_id: str, monto: str) -> None:
    """Registra una proyección manual en moneda funcional."""
    respuesta = cliente.post(
        f"/cash_management/cash-forecast/{forecast_id}/entry/add",
        data={
            "type": "Income",
            "concept": f"Ingreso {monto}",
            "currency": "NIO",
            "amount": monto,
            "estimated_date": FECHA_PROYECCION,
        },
    )
    assert respuesta.status_code in (302, 303), respuesta.get_data(as_text=True)


def test_comparativo_muestra_estados_y_zonas_traducidos(entorno_contable_aislado, reloj_pronostico):
    """El comparativo usa Borrador/Aprobado y zonas traducidas, nunca códigos crudos.

    ``reloj_pronostico`` fija el «hoy» del cálculo: sin él, al acercarse la
    fecha de proyección el período pasa a la zona actual y la regla que excluye
    las proyecciones manuales devengadas deja la comparación en ceros.
    """
    if os.environ.get("CACAO_ACCOUNTING_DESKTOP", "").strip().lower() in {"1", "true", "yes", "on"}:
        pytest.skip("El comparativo de pronósticos no aplica en modo escritorio.")
    app = entorno_contable_aislado.app
    admin_id = str(inspect(entorno_contable_aislado.admin_user).identity[0])

    def _cliente():
        cliente = app.test_client()
        with cliente.session_transaction() as sesion:
            sesion["_user_id"] = admin_id
            sesion["_fresh"] = True
        return cliente

    sufijo = uuid4().hex[:8]
    cliente = _cliente()

    borrador_id = _crear_pronostico(cliente, f"base-{sufijo}")
    aprobado_id = _crear_pronostico(cliente, f"escenario-{sufijo}")
    _agregar_entrada(cliente, borrador_id, "100")
    _agregar_entrada(cliente, aprobado_id, "50")
    aprobacion = cliente.post(f"/cash_management/cash-forecast/{aprobado_id}/approve")
    assert aprobacion.status_code in (302, 303), "El pronóstico borrador debe poder aprobarse."

    # Cliente nuevo: sin mensajes flash de la aprobación en la página comparada.
    respuesta = _cliente().get(
        f"/cash_management/cash-forecast/compare?company=cacao&base_id={borrador_id}&compare_id={aprobado_id}"
    )

    assert respuesta.status_code == 200
    parser = _ComparisonContentParser()
    parser.feed(respuesta.get_data(as_text=True))
    texto_visible = " ".join(parser.visible_text)

    # Los estados del escenario base y del comparado se renderizan con su etiqueta.
    assert "Borrador" in texto_visible, "El escenario base debe mostrar la etiqueta Borrador."
    assert "Aprobado" in texto_visible, "El escenario comparado debe mostrar la etiqueta Aprobado."
    # El selector de escenarios también anuncia el estado de cada pronóstico.
    assert f"base-{sufijo} (Borrador)" in texto_visible
    assert f"escenario-{sufijo} (Aprobado)" in texto_visible

    # Las zonas de la comparación solo pueden ser etiquetas traducidas.
    zonas = [zone for row in parser.table_rows if row for zone in ETIQUETAS_ZONA_TRADUCIDAS if zone in row[0]]
    assert zonas, "La tabla de comparación debe renderizar la zona de cada período."

    # Ningún código interno llega al HTML como etiqueta.
    for codigo in ("Current", "Projected", "Draft", "Approved"):
        assert codigo not in texto_visible, f"El código crudo {codigo} no debe aparecer en el comparativo."

    # Los importes se muestran en la moneda funcional de la compañía.
    assert "NIO 100.00" in texto_visible
    assert "NIO 50.00" in texto_visible
    assert "NIO -50.00" in texto_visible  # 50 comparado - 100 base
