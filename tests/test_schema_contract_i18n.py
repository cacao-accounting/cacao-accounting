# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1898: el contrato de esquema conserva sus mensajes traducibles intactos."""

from __future__ import annotations

import gettext
import re
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
LOCALES = RAIZ / "cacao_accounting" / "translations"
# Los dos módulos que definen la máquina de estados y su exposición en consola.
MODULOS = (RAIZ / "cacao_accounting" / "database" / "helpers.py", RAIZ / "cacao_accounting" / "cli.py")
# Un acento sustituido por ``?`` convierte el msgid en una clave nueva: el catálogo
# devuelve el español y el usuario angloparlante ve el mojibake sin ningún error.
MENSAJES_ESQUEMA = {
    "Inserta datos de ejemplo despu\u00e9s de crear la base.": "Insert example data after creating the database.",
    "La base de datos existente ser\u00e1 reemplazada.": "The existing database will be replaced.",
    "Se est\u00e1n usando usuario y contrase\u00f1a predeterminados para el setup inicial.": "Default username and password are being used for initial setup.",
    "La base de datos no est\u00e1 inicializada; ejecute primero 'cacaoctl db init'.": "The database is not initialized; run 'cacaoctl db init' first.",
    "La base de datos est\u00e1 incompleta o no es compatible; desc\u00e1rtela y cree una nueva con 'cacaoctl db reset --force'.": "The database is incomplete or incompatible; discard it and create a new one with 'cacaoctl db reset --force'.",
    "La base de datos est\u00e1 vac\u00eda; ejecute primero 'cacaoctl db init'.": "The database is empty; run 'cacaoctl db init' first.",
    'Alembic conserva solo el baseline; no se aplican migraciones.': 'Alembic keeps only the baseline; no migrations are applied.',
}
MOJIBAKE = re.compile(r"[A-Za-z]\?[A-Za-z]")


def _catalogo_ingles() -> gettext.NullTranslations:
    """Carga el binario de inglés que consume la app en tiempo de ejecución."""
    return gettext.translation("messages", localedir=str(LOCALES), languages=["en"])


def test_fuentes_del_contrato_de_esquema_sin_acentos_perdidos():
    """Ningún módulo del contrato puede reintroducir una palabra con ``?``."""
    for modulo in MODULOS:
        lineas = modulo.read_text(encoding="utf-8").splitlines()
        for numero, linea in enumerate(lineas, start=1):
            assert not MOJIBAKE.search(linea), f"{modulo.name}:{numero}: {linea.strip()}"


def test_mensajes_de_esquema_tienen_traduccion_inglesa():
    """Los seis msgids del asistente y de ``db migrate`` se resuelven en inglés."""
    catalogo = _catalogo_ingles()
    for msgid, esperado in MENSAJES_ESQUEMA.items():
        assert catalogo.gettext(msgid) == esperado, msgid


def test_msgid_corrupto_se_devuelve_crudo():
    """Control de la guarda: la variante sin acentos no existe en el catálogo."""
    catalogo = _catalogo_ingles()
    corrupto = "La base de datos no est? inici?lizada; ejecute primero 'cacaoctl db init'."
    assert catalogo.gettext(corrupto) == corrupto
