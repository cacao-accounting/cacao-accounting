# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""El mapping predeterminado de landed cost está disponible en cada catálogo."""

from __future__ import annotations

import csv
from pathlib import Path

import pytest

from cacao_accounting.contabilidad.default_accounts import load_catalog_default_mapping

CATALOGS = Path(__file__).parents[1] / "cacao_accounting" / "contabilidad" / "ctas" / "catalogos"
CATALOG_FILES = ("base_es.csv", "base_en.csv", "niif_pymes_es.csv", "ifrs_smes_en.csv", "us_gaap.csv")


@pytest.mark.parametrize("catalog_name", CATALOG_FILES)
def test_catalogo_asigna_cuenta_separada_de_landed_cost(catalog_name: str) -> None:
    """La cuenta configurada existe como hoja de pasivo tipada como puente."""
    catalog_path = CATALOGS / catalog_name
    mapping = load_catalog_default_mapping(catalog_path)
    account_code = mapping["landed_cost_pending_account_id"]

    with catalog_path.open(encoding="utf-8", newline="") as source:
        account = next(row for row in csv.DictReader(source) if row["codigo"] == account_code)

    assert account["rubro"] == "Liability"
    assert account["grupo"] in {"0", "False"}
    assert account["account_type"] == "bridge"
    assert account["nombre"]
