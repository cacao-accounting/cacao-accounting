# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2829: las cuentas de gasto del catálogo declaran su tipo de cuenta.

Sin ``account_type`` la cuenta no aparece en los selectores que filtran por tipo
(gasto, impuesto, inventario, etc.) y la compañía recién creada queda
parcialmente configurada.  Los tipos específicos ya declarados (por ejemplo
``cost_of_goods_sold``) se conservan; solo se exige que ninguna cuenta de gasto
quede sin tipo.
"""

from __future__ import annotations

import csv
from pathlib import Path

from cacao_accounting import create_app
from cacao_accounting.config import configuracion
from cacao_accounting.contabilidad.ctas import base_es, cargar_catalogos
from cacao_accounting.database import Accounts, Currency, Entity, database

CATALOGOS = Path(__file__).resolve().parents[1] / "cacao_accounting" / "contabilidad" / "ctas" / "catalogos"


def _filas(nombre: str) -> list[dict[str, str]]:
    """Carga un catálogo CSV como lista de filas."""
    with (CATALOGOS / nombre).open(encoding="utf-8", newline="") as archivo:
        return list(csv.DictReader(archivo))


def test_todas_las_cuentas_de_gasto_de_los_catalogos_declaran_tipo():
    """Ninguna cuenta con clasificación Expense queda sin account_type."""
    sin_tipo: list[str] = []
    for ruta in sorted(CATALOGOS.glob("*.csv")):
        for fila in _filas(ruta.name):
            if fila["rubro"].strip().lower() == "expense" and not fila["account_type"].strip():
                sin_tipo.append(f"{ruta.name}:{fila['codigo']}")
    assert sin_tipo == []


def test_la_carga_del_catalogo_persiste_el_tipo_de_las_cuentas_de_gasto():
    """Al crear la compañía, las cuentas de gasto llegan con account_type."""
    application = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "WTF_CSRF_ENABLED": False,
            "TESTING": True,
            "MODO_ESCRITORIO": True,
        }
    )
    with application.app_context():
        database.create_all()
        database.session.add_all(
            [
                Currency(code="NIO", name="Córdoba", decimals=2, active=True, default=True),
                Entity(
                    code="CTAS2829",
                    name="Catalogo",
                    company_name="Catalogo SA",
                    tax_id="J-2829",
                    currency="NIO",
                    enabled=True,
                    status="default",
                ),
            ]
        )
        database.session.commit()

        cargar_catalogos(base_es, "CTAS2829", moneda="NIO")
        database.session.commit()

        gastos = database.session.execute(
            database.select(Accounts.code, Accounts.account_type).filter_by(entity="CTAS2829", classification="Expense")
        ).all()
        assert gastos
        assert [codigo for codigo, tipo in gastos if not tipo] == []
        assert any(tipo == "expense" for _, tipo in gastos)

        database.session.remove()
        database.engine.dispose()
