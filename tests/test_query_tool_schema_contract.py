# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes
"""Contratos de parámetros publicados por los esquemas de query tools."""

from __future__ import annotations

import pytest

from cacao_accounting.query_tools.schemas.accounting import (
    ACCOUNTING_PERIODS_PARAMS,
    ACCOUNTS_SEARCH_PARAMS,
    GENERAL_LEDGER_PARAMS,
    TRIAL_BALANCE_PARAMS,
)
from cacao_accounting.query_tools.schemas.audit_trail import DOCUMENT_TIMELINE_PARAMS
from cacao_accounting.query_tools.schemas.banking import BANKING_ACCOUNTS_PARAMS, BANKING_TRANSACTIONS_PARAMS
from cacao_accounting.query_tools.schemas.companies import COMPANIES_LIST_PARAMS, COMPANIES_LIST_RESPONSE
from cacao_accounting.query_tools.schemas.common import (
    COMPANY_PARAM,
    DATE_FILTERS,
    ERROR_RESPONSE,
    PAGINATED_RESPONSE,
    PAGINATION_PARAMS,
)
from cacao_accounting.query_tools.schemas.documents import DOCUMENTS_FLOW_PARAMS
from cacao_accounting.query_tools.schemas.payables import PAYABLES_AGING_PARAMS, PAYABLES_OPEN_DOCUMENTS_PARAMS
from cacao_accounting.query_tools.schemas.receivables import (
    RECEIVABLES_AGING_PARAMS,
    RECEIVABLES_OPEN_DOCUMENTS_PARAMS,
)

PARAMETER_SCHEMAS = {
    "companies": COMPANIES_LIST_PARAMS,
    "accounting_periods": ACCOUNTING_PERIODS_PARAMS,
    "accounts_search": ACCOUNTS_SEARCH_PARAMS,
    "trial_balance": TRIAL_BALANCE_PARAMS,
    "general_ledger": GENERAL_LEDGER_PARAMS,
    "receivables_aging": RECEIVABLES_AGING_PARAMS,
    "receivables_open_documents": RECEIVABLES_OPEN_DOCUMENTS_PARAMS,
    "payables_aging": PAYABLES_AGING_PARAMS,
    "payables_open_documents": PAYABLES_OPEN_DOCUMENTS_PARAMS,
    "banking_accounts": BANKING_ACCOUNTS_PARAMS,
    "banking_transactions": BANKING_TRANSACTIONS_PARAMS,
    "documents_flow": DOCUMENTS_FLOW_PARAMS,
    "document_timeline": DOCUMENT_TIMELINE_PARAMS,
}


@pytest.mark.parametrize("schema_name,schema", PARAMETER_SCHEMAS.items())
def test_esquemas_de_parametros_tienen_objeto_y_requeridos_validos(schema_name, schema):
    """Cada endpoint declara un objeto y solo exige propiedades documentadas."""
    assert schema["type"] == "object", schema_name
    assert isinstance(schema["properties"], dict), schema_name
    assert set(schema.get("required", [])).issubset(schema["properties"]), schema_name
    assert all(property_schema.get("type") for property_schema in schema["properties"].values()), schema_name


@pytest.mark.parametrize("schema_name,schema", PARAMETER_SCHEMAS.items())
def test_esquemas_paginables_comparten_limites_de_paginacion(schema_name, schema):
    """Los endpoints paginados conservan página positiva y el tope de 500."""
    properties = schema["properties"]
    if "page" not in properties:
        pytest.skip(f"{schema_name} no es un endpoint paginado")

    assert properties["page"]["type"] == "integer", schema_name
    assert properties["page"].get("default", 1) == 1, schema_name
    assert properties["page"].get("minimum", 1) >= 1, schema_name
    assert properties["page_size"]["type"] == "integer", schema_name
    assert properties["page_size"].get("maximum") == 500, schema_name


def test_esquemas_comunes_definen_filtros_fecha_y_paginacion_de_respuesta():
    """Los fragmentos compartidos describen fechas ISO y la forma de paginación."""
    assert PAGINATION_PARAMS["page"]["minimum"] == 1
    assert PAGINATION_PARAMS["page_size"]["maximum"] == 500
    assert {name: value["format"] for name, value in DATE_FILTERS.items()} == {
        "date_from": "date",
        "date_to": "date",
    }
    assert PAGINATED_RESPONSE["properties"]["items"]["type"] == "array"
    assert PAGINATED_RESPONSE["properties"]["has_next_page"]["type"] == "boolean"
    assert COMPANY_PARAM["company_id"]["required"] is True
    assert ERROR_RESPONSE["properties"]["error"]["properties"]["code"]["type"] == "string"


def test_esquema_de_companias_documenta_campos_de_respuesta_del_listado():
    """La respuesta de compañías conserva las claves consumidas por clientes."""
    properties = COMPANIES_LIST_RESPONSE["properties"]
    assert {"code", "company_name", "tax_id", "currency", "country", "enabled"}.issubset(
        properties["items"]["items"]["properties"]
    )


@pytest.mark.parametrize(
    ("schema", "expected_required"),
    [
        (ACCOUNTING_PERIODS_PARAMS, {"company_id"}),
        (ACCOUNTS_SEARCH_PARAMS, {"company_id"}),
        (TRIAL_BALANCE_PARAMS, {"company_id", "ledger_id", "date_from", "date_to"}),
        (GENERAL_LEDGER_PARAMS, {"company_id", "ledger_id", "date_from", "date_to"}),
        (RECEIVABLES_AGING_PARAMS, {"company_id", "as_of_date"}),
        (RECEIVABLES_OPEN_DOCUMENTS_PARAMS, {"company_id"}),
        (PAYABLES_AGING_PARAMS, {"company_id", "as_of_date"}),
        (PAYABLES_OPEN_DOCUMENTS_PARAMS, {"company_id"}),
        (BANKING_ACCOUNTS_PARAMS, {"company_id"}),
        (BANKING_TRANSACTIONS_PARAMS, {"company_id"}),
        (DOCUMENTS_FLOW_PARAMS, {"company_id", "document_type", "document_id"}),
        (DOCUMENT_TIMELINE_PARAMS, {"company_id", "document_type", "document_id"}),
    ],
)
def test_esquemas_conservan_campos_obligatorios_de_endpoint(schema, expected_required):
    """Cambiar accidentalmente filtros obligatorios rompe este contrato."""
    assert set(schema.get("required", [])) == expected_required
