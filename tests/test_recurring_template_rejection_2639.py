# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2639: un rechazo de plantilla recurrente avisa y conserva lo capturado.

Si la moneda faltaba, ``validate_on_submit`` fallaba y la vista se
re-renderizaba sin mensaje ni estado inicial: Alpine vaciaba código, nombre y
fechas, y los asientos se perdían. El estado enviado debe reinyectarse en
cualquier rechazo, no solo en los errores del servicio.
"""

# pylint: disable=redefined-outer-name  # pytest inyecta fixtures como argumentos.

from __future__ import annotations

import json
import re

from cacao_accounting.database import RecurringJournalTemplate, database

RUTA = "/accounting/journal/recurring/new"


def _estado_inicial(html: str) -> dict:
    """Extrae el initialJournal que la plantilla entrega al componente Alpine."""
    match = re.search(r"recurringJournalForm\(\{ initialJournal: (\{.*\}) \}\)", html)
    assert match, "No se encontró recurringJournalForm en la plantilla renderizada"
    return json.loads(match.group(1))


def _linea(account_code: str, account_label: str, debit: str, credit: str) -> dict[str, str]:
    """Línea contable como la serializa el formulario."""
    return {
        "account_code": account_code,
        "account_label": account_label,
        "debit": debit,
        "credit": credit,
        "description": "",
        "cost_center": "",
        "unit": "",
        "project": "",
        "party_type": "",
        "party_id": "",
    }


def test_rechazo_por_moneda_avisa_y_conserva_el_formulario(app, authenticated_client):
    """El error de moneda se muestra y el estado enviado vuelve al formulario."""
    items = [
        _linea("1101", "11.01.001.001 - Efectivo", "100", "0"),
        _linea("2105", "21.05.001 - Impuesto por Pagar Ventas", "0", "100"),
    ]

    response = authenticated_client("admin").post(
        RUTA,
        data={
            "code": "REC-QA-01",
            "name": "Recurrente QA 2611",
            "company": "cacao",
            "ledger_id": "LOCAL",
            "start_date": "2026-12-15",
            "end_date": "2027-12-31",
            "frequency": "monthly",
            "currency": "",
            "description": "Plantilla de prueba",
            "naming_series_id": "",
            "books": ["LOCAL"],
            "items_json": json.dumps(items),
        },
    )

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    alerta = re.search(r'<div class="alert alert-danger"[\s\S]*?</div>', html)
    assert alerta is not None, "El rechazo no muestra ningún mensaje"
    assert "Moneda" in alerta.group(0), alerta.group(0)
    assert "obligatorio" in alerta.group(0).lower(), alerta.group(0)

    estado = _estado_inicial(html)
    assert estado["code"] == "REC-QA-01"
    assert estado["name"] == "Recurrente QA 2611"
    assert estado["company"] == "cacao"
    assert estado["start_date"] == "2026-12-15"
    assert estado["end_date"] == "2027-12-31"
    assert estado["books"] == ["LOCAL"]
    assert [linea["account_code"] for linea in estado["lines"]] == ["1101", "2105"]

    with app.app_context():
        assert (
            database.session.execute(
                database.select(RecurringJournalTemplate).filter_by(code="REC-QA-01")
            ).scalar_one_or_none()
            is None
        )
