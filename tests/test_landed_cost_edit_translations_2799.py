# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2799: las cadenas nuevas del método de prorrateo por cargo están traducidas al inglés."""

from pathlib import Path

from babel.messages.pofile import read_po

CATALOGO_INGLES = Path(__file__).resolve().parents[1] / "cacao_accounting/translations/en/LC_MESSAGES/messages.po"


def _catalogo():
    with CATALOGO_INGLES.open(encoding="utf-8") as archivo:
        return read_po(archivo)


def test_cadenas_del_metodo_por_cargo_traducidas_al_ingles():
    """Los msgid visibles del selector por cargo existen con traducción no vacía."""
    catalogo = _catalogo()
    assert catalogo["Por Valor Corriente"].string == "By Current Value"
    assert catalogo["Método del embarque"].string == "Shipment method"
