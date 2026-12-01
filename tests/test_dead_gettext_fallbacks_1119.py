# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Regresión #1119: no quedan wrappers gettext muertos ni recursivos.

La traducción se centraliza en ``cacao_accounting.i18n._``, que cae a la
identidad cuando Flask-Babel no está disponible. Los módulos afectados no deben
volver a definir un ``_fallback_gettext`` local (que además se autorreferenciaba).
"""

from __future__ import annotations

import importlib

import pytest

MODULOS_AFECTADOS = [
    "cacao_accounting.reportes.cash_flow",
    "cacao_accounting.reportes.routes",
    "cacao_accounting.reportes.helpers",
    "cacao_accounting.reportes.periods",
    "cacao_accounting.fiscal_preview_service",
    "cacao_accounting.accounting_engine.document_builders",
]


@pytest.mark.parametrize("nombre_modulo", MODULOS_AFECTADOS)
def test_modulos_no_definen_fallback_gettext_local(nombre_modulo):
    """Ningún módulo reintroduce el wrapper recursivo eliminado."""
    modulo = importlib.import_module(nombre_modulo)

    assert not hasattr(modulo, "_fallback_gettext")


def test_gettext_central_devuelve_identidad_sin_contexto_babel():
    """La ruta sin contexto Babel mantiene la cadena sin traducir."""
    from cacao_accounting.i18n import _

    assert _("Periodo contable") == "Periodo contable"
