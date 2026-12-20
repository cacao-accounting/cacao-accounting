# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes
"""Pruebas de rutas administrativas con consumidores de UI activos."""

from __future__ import annotations

from uuid import uuid4

import pytest

from cacao_accounting.admin import routes
from cacao_accounting.database import DimensionType, DimensionValue, PartyGroup, database


def test_lista_modulos_renderiza_catalogo_administrativo(authenticated_client):
    """La vista enlazada desde navegación muestra módulos disponibles."""
    response = authenticated_client("admin").get("/settings/modules")
    assert response.status_code == 200
    assert "Módulos" in response.get_data(as_text=True)


def test_configuracion_idioma_guarda_un_codigo_valido(authenticated_client):
    """La configuración de idioma acepta un idioma publicado por el catálogo."""
    response = authenticated_client("admin").post("/settings/language", data={"language": "es"})
    assert response.status_code == 302
    assert response.headers["Location"].endswith("/settings/language")


def test_email_log_filtra_por_estado_y_renderiza(authenticated_client, monkeypatch):
    """La bitácora de correo se puede consultar en modo cloud con filtros."""
    monkeypatch.setattr(routes, "is_desktop_mode", lambda: False)
    response = authenticated_client("admin").get("/settings/email-log?status=failed")
    assert response.status_code == 200
    assert "Bitácora" in response.get_data(as_text=True)


@pytest.mark.parametrize("fails", [False, True])
def test_email_log_retry_reintenta_y_regresa_a_bitacora(authenticated_client, monkeypatch, fails):
    """La acción de la plantilla invoca el reintento y conserva el destino."""
    from cacao_accounting.messaging import email

    monkeypatch.setattr(routes, "is_desktop_mode", lambda: False)
    calls = []

    def retry(queue_id):
        calls.append(queue_id)
        if fails:
            raise email.EmailError("No se pudo enviar")

    monkeypatch.setattr(email, "retry_email_queue_item", retry)
    response = authenticated_client("admin").post("/settings/email-log/queue-1/retry")
    assert response.status_code == 302
    assert response.headers["Location"].endswith("/settings/email-log")
    assert calls == ["queue-1"]


def test_alternar_grupo_tercero_cambia_estado_persistido(authenticated_client):
    """El formulario de grupo alterna su estado y vuelve a su listado."""
    group = PartyGroup(group_type="customer", name=f"Prueba {uuid4().hex[:8]}", is_active=True)
    database.session.add(group)
    database.session.commit()
    response = authenticated_client("admin").post(f"/settings/party-groups/{group.id}/toggle")
    database.session.refresh(group)
    assert response.status_code == 302
    assert group.is_active is False


def test_alternar_valor_dimension_cambia_estado_persistido(authenticated_client):
    """El formulario del valor dimensional alterna el valor seleccionado."""
    dimension_type = DimensionType(name=f"Tipo {uuid4().hex[:8]}", is_active=True)
    database.session.add(dimension_type)
    database.session.flush()
    value = DimensionValue(
        dimension_type_id=dimension_type.id,
        value=f"Valor {uuid4().hex[:8]}",
        normalized_value="placeholder",
        is_active=True,
    )
    database.session.add(value)
    database.session.commit()
    response = authenticated_client("admin").post(f"/settings/dimensions/values/{value.id}/toggle")
    database.session.refresh(value)
    assert response.status_code == 302
    assert value.is_active is False


def test_alternar_tipo_dimension_cambia_estado_persistido(authenticated_client):
    """El formulario del tipo dimensional alterna el tipo seleccionado."""
    dimension_type = DimensionType(name=f"Tipo {uuid4().hex[:8]}", is_active=True)
    database.session.add(dimension_type)
    database.session.commit()
    response = authenticated_client("admin").post(f"/settings/dimensions/types/{dimension_type.id}/toggle")
    database.session.refresh(dimension_type)
    assert response.status_code == 302
    assert dimension_type.is_active is False


def test_lista_reglas_mapeo_libros_renderiza_consulta(authenticated_client):
    """La página enlazada desde navegación presenta la administración de reglas."""
    response = authenticated_client("admin").get("/settings/ledger-mapping-rules")
    assert response.status_code == 200
    assert "Reglas de mapeo" in response.get_data(as_text=True)


def test_desactivar_regla_mapeo_libros_delega_y_redirige(authenticated_client, monkeypatch):
    """La acción de plantilla delega la desactivación y vuelve al listado."""
    calls = []

    def deactivate(rule_id):
        calls.append(rule_id)

    monkeypatch.setattr(routes, "deactivate_ledger_mapping_rule", deactivate)
    response = authenticated_client("admin").post("/settings/ledger-mapping-rules/rule-1/deactivate")
    assert response.status_code == 302
    assert response.headers["Location"].endswith("/settings/ledger-mapping-rules")
    assert calls == ["rule-1"]
