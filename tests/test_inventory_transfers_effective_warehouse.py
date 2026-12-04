# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1729: el filtro de bodega usa las bodegas efectivas de la línea."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

from cacao_accounting.database import StockEntry, StockEntryItem, Warehouse, database
from cacao_accounting.reportes.services import OperationalReportFilters, get_inventory_transfers


def test_filtra_por_bodega_efectiva_de_linea_y_encabezado(entorno_contable_aislado):
    """line.source/target tienen prioridad; el encabezado aplica si la línea no informa."""
    app = entorno_contable_aislado.app
    sufijo = uuid4().hex[:5]
    origen_linea = f"LA{sufijo}"
    destino_linea = f"LB{sufijo}"
    origen_cabecera = f"HA{sufijo}"
    with app.app_context():
        database.session.add_all(
            [
                Warehouse(code=origen_linea, name="Origen linea", company="cacao"),
                Warehouse(code=destino_linea, name="Destino linea", company="cacao"),
                Warehouse(code=origen_cabecera, name="Origen cabecera", company="cacao"),
            ]
        )
        database.session.flush()
        entrada = StockEntry(
            company="cacao",
            purpose="material_transfer",
            posting_date=date(2026, 5, 15),
            docstatus=1,
            document_no=f"TR-{sufijo}",
            from_warehouse=origen_cabecera,
            to_warehouse=None,
        )
        database.session.add(entrada)
        database.session.flush()
        database.session.add(
            StockEntryItem(
                stock_entry_id=entrada.id,
                item_code="ART01",
                source_warehouse=origen_linea,
                target_warehouse=destino_linea,
                qty=Decimal("1"),
                qty_in_base_uom=Decimal("1"),
                uom="UND",
            )
        )
        database.session.commit()

        filtros = OperationalReportFilters(company="cacao", warehouse=origen_linea)
        filas = get_inventory_transfers(filtros).rows
        assert len(filas) == 1
        assert filas[0].values["from_warehouse"] == origen_linea
        assert filas[0].values["to_warehouse"] == destino_linea

        filtros_destino = OperationalReportFilters(company="cacao", warehouse=destino_linea)
        filas_destino = get_inventory_transfers(filtros_destino).rows
        assert len(filas_destino) == 1
        assert filas_destino[0].values["to_warehouse"] == destino_linea

        filtros_cabecera = OperationalReportFilters(company="cacao", warehouse=origen_cabecera)
        assert not get_inventory_transfers(filtros_cabecera).rows


def test_usa_bodega_de_cabecera_cuando_la_linea_la_omite(entorno_contable_aislado):
    """Una línea sin bodegas propias hereda las del encabezado para el filtro."""
    app = entorno_contable_aislado.app
    sufijo = uuid4().hex[:5]
    origen = f"HC{sufijo}"
    destino = f"HD{sufijo}"
    with app.app_context():
        database.session.add_all(
            [
                Warehouse(code=origen, name="Origen cabecera", company="cacao"),
                Warehouse(code=destino, name="Destino cabecera", company="cacao"),
            ]
        )
        database.session.flush()
        entrada = StockEntry(
            company="cacao",
            purpose="material_transfer",
            posting_date=date(2026, 5, 15),
            docstatus=1,
            document_no=f"TR-H-{sufijo}",
            from_warehouse=origen,
            to_warehouse=destino,
        )
        database.session.add(entrada)
        database.session.flush()
        database.session.add(
            StockEntryItem(
                stock_entry_id=entrada.id,
                item_code="ART01",
                qty=Decimal("1"),
                qty_in_base_uom=Decimal("1"),
                uom="UND",
            )
        )
        database.session.commit()
        filas = get_inventory_transfers(OperationalReportFilters(company="cacao", warehouse=origen)).rows
        assert len(filas) == 1
        assert filas[0].values["from_warehouse"] == origen
        assert filas[0].values["to_warehouse"] == destino
