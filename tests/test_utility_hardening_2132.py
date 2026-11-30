# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2132: endurece utilidades numéricas, módulos y propuestas concurrentes."""

from __future__ import annotations

import pytest
from sqlalchemy.exc import IntegrityError

from cacao_accounting.database import ApprovalRequest, User, database
from cacao_accounting.modulos import _parse_plugin_module_name
from cacao_accounting.num2words import num2words


@pytest.mark.parametrize("value", ["NaN", "Infinity", "-Infinity", "texto"])
def test_num2words_rechaza_importes_no_finitos_o_invalidos(value):
    """NaN, infinito y texto no se convierten silenciosamente a cero."""
    with pytest.raises(ValueError):
        num2words(value, currency="USD", lang="es")


@pytest.mark.parametrize("value", [10**18, 10**24])
def test_num2words_soporta_importes_grandes_sin_index_error(value):
    """Las escalas declaradas cubren importes de un trillón y un cuatrillón."""
    texto = num2words(value, currency="USD", lang="es")
    assert "USD" in texto
    assert "IndexError" not in texto


def test_paquete_con_prefijo_exacto_no_registra_modulo_vacio():
    """El prefijo sin sufijo conserva el nombre completo como fallback."""
    assert _parse_plugin_module_name("cacao_accounting_modulo_") == "cacao_accounting_modulo_"
    assert _parse_plugin_module_name("cacao_accounting_modulo_ventas") == "ventas"


def test_unicidad_de_propuestas_pendientes(entorno_contable_aislado):
    """Solo puede existir una propuesta Pending Approval por documento y compañía."""
    with entorno_contable_aislado.app.app_context():
        admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        first = ApprovalRequest(
            document_type="config_change",
            document_id="config:cacao",
            company_id="cacao",
            requested_by=admin.id,
            status="Pending Approval",
        )
        database.session.add(first)
        database.session.commit()

        database.session.add(
            ApprovalRequest(
                document_type="config_change",
                document_id="config:cacao",
                company_id="cacao",
                requested_by=admin.id,
                status="Pending Approval",
            )
        )
        with pytest.raises(IntegrityError):
            database.session.commit()
        database.session.rollback()

        database.session.add(
            ApprovalRequest(
                document_type="config_change",
                document_id="config:cacao",
                company_id="cacao",
                requested_by=admin.id,
                status="Approved",
            )
        )
        database.session.commit()
