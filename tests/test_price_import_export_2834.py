# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2834: exportación e importación previsualizada de precios."""

from __future__ import annotations

import io
from datetime import date
from decimal import Decimal
from uuid import uuid4

from openpyxl import load_workbook
import pytest
from sqlalchemy import update
from sqlalchemy.orm import Session

from cacao_accounting.database import Item, ItemPrice, PriceList, UOM, database
from cacao_accounting.price_management import (
    PRICE_IMPORT_HEADERS,
    PriceImportError,
    apply_price_import,
    build_price_export,
    _parse_price_rows,
    preview_price_import,
)


def _csv_import(company: str, price_list: str, item: str, rows: list[tuple[str, str, str, str]]) -> bytes:
    lines = [",".join(PRICE_IMPORT_HEADERS)]
    for uom, price, min_qty, valid_from in rows:
        lines.append(f"{company},{price_list},{item},{uom},{price},{min_qty},{valid_from},")
    return ("\n".join(lines) + "\n").encode("utf-8")


def _seed_prices(app) -> dict[str, str]:
    suffix = uuid4().hex[:6]
    with app.app_context():
        uom = database.session.execute(database.select(UOM).filter_by(code="UND")).scalar_one_or_none()
        if uom is None:
            uom = UOM(code="UND", name="Unidad", is_active=True)
            database.session.add(uom)
        item = Item(
            code=f"IMP-{suffix}",
            name=f"Artículo importación {suffix}",
            item_type="service",
            is_stock_item=False,
            is_sale_item=True,
            default_uom="UND",
            is_active=True,
        )
        price_list = PriceList(
            name=f"Lista importación {suffix}",
            company="cacao",
            currency="NIO",
            is_selling=True,
            is_active=True,
        )
        database.session.add_all([item, price_list])
        database.session.flush()
        existing = ItemPrice(
            item_code=item.code,
            price_list_id=price_list.id,
            uom="UND",
            price=Decimal("10"),
            min_qty=Decimal("0"),
        )
        untouched = ItemPrice(
            item_code=item.code,
            price_list_id=price_list.id,
            uom="UND",
            price=Decimal("20"),
            min_qty=Decimal("7"),
            valid_from=date(2026, 1, 1),
        )
        database.session.add_all([existing, untouched])
        database.session.commit()
        return {
            "item": item.code,
            "price_list": price_list.name,
            "price_list_id": price_list.id,
            "existing_id": existing.id,
            "untouched_id": untouched.id,
        }


def _cleanup(app, ids: dict[str, str]) -> None:
    with app.app_context():
        database.session.rollback()
        database.session.execute(database.delete(ItemPrice).where(ItemPrice.price_list_id == ids["price_list_id"]))
        price_list = database.session.get(PriceList, ids["price_list_id"])
        if price_list is not None:
            database.session.delete(price_list)
        item = database.session.execute(database.select(Item).filter_by(code=ids["item"])).scalar_one_or_none()
        if item is not None:
            database.session.delete(item)
        database.session.commit()


def test_previsualizacion_y_confirmacion_actualizan_y_crean(app, entorno_contable, authenticated_client):
    """La previsualización no escribe; confirmar crea, actualiza y reporta errores."""
    del entorno_contable
    ids = _seed_prices(app)
    client = authenticated_client("admin")
    csv_bytes = _csv_import(
        "cacao",
        ids["price_list"],
        ids["item"],
        [
            ("UND", "15.00", "0", ""),
            ("UND", "15.00", "5", ""),
            ("UND", "20.00", "7", "2026-01-01"),
            ("UND", "-1.00", "9", ""),
        ],
    )
    try:
        preview_response = client.post(
            "/settings/item-prices/import/preview",
            data={"file": (io.BytesIO(csv_bytes), "precios.csv")},
            content_type="multipart/form-data",
        )
        assert preview_response.status_code == 200
        preview_html = preview_response.get_data(as_text=True)
        assert "Actualizar" in preview_html
        assert "Crear" in preview_html
        assert "Sin cambios" in preview_html
        assert "Error" in preview_html
        with app.app_context():
            assert database.session.get(ItemPrice, ids["existing_id"]).price == Decimal("10")
            assert (
                database.session.execute(database.select(ItemPrice).filter_by(price_list_id=ids["price_list_id"]))
                .scalars()
                .all()
                .__len__()
                == 2
            )

        confirm_response = client.post("/settings/item-prices/import/confirm", follow_redirects=True)
        assert confirm_response.status_code == 200
        confirm_html = confirm_response.get_data(as_text=True)
        assert "Importación completada" in confirm_html
        assert "1 creados" in confirm_html
        assert "1 actualizados" in confirm_html
        # El resumen reporta el conteo de filas con error, no una lista vacía,
        # y una importación con errores se presenta como advertencia (#2834).
        assert "1 errores" in confirm_html
        assert "[] errores" not in confirm_html
        assert "alert-warning" in confirm_html
        with app.app_context():
            assert database.session.get(ItemPrice, ids["existing_id"]).price == Decimal("15.00")
            assert database.session.get(ItemPrice, ids["untouched_id"]).price == Decimal("20.00")
            created = database.session.execute(
                database.select(ItemPrice).filter_by(
                    price_list_id=ids["price_list_id"],
                    item_code=ids["item"],
                    min_qty=Decimal("5"),
                )
            ).scalar_one()
            assert created.price == Decimal("15.00")

        repeated_preview = client.post(
            "/settings/item-prices/import/preview",
            data={"file": (io.BytesIO(csv_bytes), "precios.csv")},
            content_type="multipart/form-data",
        )
        repeated_html = repeated_preview.get_data(as_text=True)
        assert repeated_preview.status_code == 200
        assert "Sin cambios" in repeated_html
        with app.app_context():
            assert (
                database.session.execute(database.select(ItemPrice).filter_by(price_list_id=ids["price_list_id"]))
                .scalars()
                .all()
                .__len__()
                == 3
            )
    finally:
        _cleanup(app, ids)


def test_confirmacion_exitosa_reporta_cero_errores_con_exito(app, entorno_contable, authenticated_client):
    """Una importación sin filas con error se presenta como éxito con conteo en cero."""
    del entorno_contable
    ids = _seed_prices(app)
    client = authenticated_client("admin")
    csv_bytes = _csv_import(
        "cacao",
        ids["price_list"],
        ids["item"],
        [
            ("UND", "12.50", "0", ""),
            ("UND", "8.00", "5", ""),
        ],
    )
    try:
        preview_response = client.post(
            "/settings/item-prices/import/preview",
            data={"file": (io.BytesIO(csv_bytes), "precios.csv")},
            content_type="multipart/form-data",
        )
        assert preview_response.status_code == 200
        confirm_response = client.post("/settings/item-prices/import/confirm", follow_redirects=True)
        assert confirm_response.status_code == 200
        confirm_html = confirm_response.get_data(as_text=True)
        assert "Importación completada" in confirm_html
        assert "1 creados" in confirm_html
        assert "1 actualizados" in confirm_html
        assert "0 errores" in confirm_html
        assert "[] errores" not in confirm_html
        assert "alert-success" in confirm_html
        with app.app_context():
            assert database.session.get(ItemPrice, ids["existing_id"]).price == Decimal("12.50")
            created = database.session.execute(
                database.select(ItemPrice).filter_by(price_list_id=ids["price_list_id"], min_qty=Decimal("5"))
            ).scalar_one()
            assert created.price == Decimal("8.00")
    finally:
        _cleanup(app, ids)


def test_confirmacion_se_bloquea_si_los_precios_cambiaron(app, entorno_contable, authenticated_client):
    """Si la base cambió entre previsualizar y confirmar no se sobreescribe el precio."""
    del entorno_contable
    ids = _seed_prices(app)
    client = authenticated_client("admin")
    csv_bytes = _csv_import("cacao", ids["price_list"], ids["item"], [("UND", "15.00", "0", "")])
    try:
        preview = client.post(
            "/settings/item-prices/import/preview",
            data={"file": (io.BytesIO(csv_bytes), "precios.csv")},
            content_type="multipart/form-data",
        )
        assert preview.status_code == 200
        with app.app_context():
            price = database.session.get(ItemPrice, ids["existing_id"])
            price.price = Decimal("11")
            database.session.commit()
        conflict = client.post("/settings/item-prices/import/confirm", follow_redirects=True)
        body = conflict.get_data(as_text=True)
        assert conflict.status_code == 200
        assert "Los datos cambiaron desde la previsualización" in body
        with app.app_context():
            assert database.session.get(ItemPrice, ids["existing_id"]).price == Decimal("11")
    finally:
        _cleanup(app, ids)


def test_aplicar_preview_no_sobrescribe_cambio_concurrente(app, entorno_contable):
    """La aplicación detecta cambios ocurridos después de crear la previsualización."""
    del entorno_contable
    ids = _seed_prices(app)
    csv_bytes = _csv_import("cacao", ids["price_list"], ids["item"], [("UND", "15.00", "0", "")])
    try:
        with app.app_context():
            preview = preview_price_import("precios.csv", csv_bytes, {ids["price_list_id"]})
            price = database.session.get(ItemPrice, ids["existing_id"])
            price.price = Decimal("11")
            database.session.commit()

            with pytest.raises(PriceImportError, match="Los datos cambiaron desde la previsualización"):
                apply_price_import(preview)

            assert database.session.get(ItemPrice, ids["existing_id"]).price == Decimal("11")
    finally:
        _cleanup(app, ids)


def test_aplicar_preview_relee_tarifa_cambiada_por_otra_sesion(app, entorno_contable):
    """A cached ORM row cannot hide a committed price change from another session."""
    del entorno_contable
    ids = _seed_prices(app)
    csv_bytes = _csv_import("cacao", ids["price_list"], ids["item"], [("UND", "15.00", "0", "")])
    try:
        with app.app_context():
            preview = preview_price_import("precios.csv", csv_bytes, {ids["price_list_id"]})
            cached_price = database.session.get(ItemPrice, ids["existing_id"])
            assert cached_price.price == Decimal("10")
            with Session(database.engine) as concurrent_session:
                concurrent_session.execute(
                    update(ItemPrice).where(ItemPrice.id == ids["existing_id"]).values(price=Decimal("11"))
                )
                concurrent_session.commit()
            assert cached_price.price == Decimal("10")
            with pytest.raises(PriceImportError, match="Los datos cambiaron desde la previsualización"):
                apply_price_import(preview)
            assert database.session.get(ItemPrice, ids["existing_id"]).price == Decimal("11")
    finally:
        _cleanup(app, ids)


def test_aplicar_preview_rechaza_tarifa_creada_concurrentemente(app, entorno_contable):
    """La aplicación no crea un duplicado si otro proceso insertó los mismos criterios."""
    del entorno_contable
    ids = _seed_prices(app)
    csv_bytes = _csv_import("cacao", ids["price_list"], ids["item"], [("UND", "15.00", "5", "")])
    try:
        with app.app_context():
            preview = preview_price_import("precios.csv", csv_bytes, {ids["price_list_id"]})
            database.session.add(
                ItemPrice(
                    item_code=ids["item"],
                    price_list_id=ids["price_list_id"],
                    uom="UND",
                    price=Decimal("12"),
                    min_qty=Decimal("5"),
                )
            )
            database.session.commit()

            with pytest.raises(PriceImportError, match="Los datos cambiaron desde la previsualización"):
                apply_price_import(preview)

            matching = (
                database.session.execute(
                    database.select(ItemPrice).filter_by(
                        price_list_id=ids["price_list_id"], item_code=ids["item"], min_qty=Decimal("5")
                    )
                )
                .scalars()
                .all()
            )
            assert len(matching) == 1
            assert matching[0].price == Decimal("12")
    finally:
        _cleanup(app, ids)


def test_aplicar_preview_rechaza_cambio_de_moneda_de_lista(app, entorno_contable):
    """Una moneda distinta no reinterpreta el precio confirmado en la preview."""
    del entorno_contable
    ids = _seed_prices(app)
    csv_bytes = _csv_import("cacao", ids["price_list"], ids["item"], [("UND", "15.00", "0", "")])
    try:
        with app.app_context():
            database.session.execute(database.delete(ItemPrice).where(ItemPrice.price_list_id == ids["price_list_id"]))
            database.session.commit()
            preview = preview_price_import("precios.csv", csv_bytes, {ids["price_list_id"]})
            price_list = database.session.get(PriceList, ids["price_list_id"])
            price_list.currency = None
            database.session.commit()

            with pytest.raises(PriceImportError, match="Los datos cambiaron desde la previsualización"):
                apply_price_import(preview)

            assert (
                database.session.execute(database.select(ItemPrice).filter_by(price_list_id=ids["price_list_id"]))
                .scalars()
                .all()
                == []
            )
    finally:
        _cleanup(app, ids)


def test_exportacion_genera_plantilla_xlsx_y_csv(app, entorno_contable, authenticated_client):
    """La descarga expone columnas legibles y el nombre de la lista, no su ULID."""
    del entorno_contable
    ids = _seed_prices(app)
    client = authenticated_client("admin")
    try:
        xlsx_response = client.get(f"/settings/item-prices/export?format=xlsx&price_list_id={ids['price_list_id']}")
        assert xlsx_response.status_code == 200
        workbook = load_workbook(io.BytesIO(xlsx_response.data))
        rows = list(workbook.active.values)
        assert tuple(rows[0]) == PRICE_IMPORT_HEADERS
        assert any(row[1] == ids["price_list"] and row[2] == ids["item"] for row in rows[1:])
        assert all(ids["price_list_id"] not in str(cell or "") for row in rows[1:] for cell in row)

        item_search = client.get(
            f"/settings/item-prices/export?format=xlsx&price_list_id={ids['price_list_id']}&search={ids['item']}"
        )
        assert item_search.status_code == 200
        searched_rows = list(load_workbook(io.BytesIO(item_search.data)).active.values)
        assert any(row[2] == ids["item"] for row in searched_rows[1:])

        csv_response = client.get(f"/settings/item-prices/export?format=csv&price_list_id={ids['price_list_id']}")
        assert csv_response.status_code == 200
        text = csv_response.get_data(as_text=True)
        assert "Compañía" in text
        assert ids["price_list"] in text
        assert ids["price_list_id"] not in text

        roundtrip = client.post(
            "/settings/item-prices/import/preview",
            data={"file": (io.BytesIO(xlsx_response.data), "precios.xlsx")},
            content_type="multipart/form-data",
        )
        assert roundtrip.status_code == 200
        roundtrip_html = roundtrip.get_data(as_text=True)
        assert "Sin cambios" in roundtrip_html
        assert "Errores" in roundtrip_html
    finally:
        _cleanup(app, ids)


def test_export_xlsx_escribe_codigos_controlados_por_usuario_como_texto():
    """Un nombre del catálogo con fórmula potencial permanece como dato literal."""
    content, _, _ = build_price_export(
        [
            {
                "Compañía": "cacao",
                "Lista de precios": '=HYPERLINK("https://example.invalid")',
                "Artículo": "ITEM-1",
                "UOM": "UND",
                "Precio": "10",
                "Cantidad mínima": "0",
                "Válido desde": "",
                "Válido hasta": "",
            }
        ],
        "xlsx",
    )

    cell = load_workbook(io.BytesIO(content)).active["B2"]
    assert cell.value == '=HYPERLINK("https://example.invalid")'
    assert cell.data_type == "s"


def test_export_csv_escapa_formula_y_preserva_el_valor_al_reimportar():
    """La protección del CSV evita fórmulas y conserva el dato al reimportarlo."""
    formula_like_name = '=HYPERLINK("https://example.invalid")'
    content, _, _ = build_price_export(
        [
            {
                "Compañía": "cacao",
                "Lista de precios": formula_like_name,
                "Artículo": "ITEM-1",
                "UOM": "UND",
                "Precio": "10",
                "Cantidad mínima": "0",
                "Válido desde": "",
                "Válido hasta": "",
            }
        ],
        "csv",
    )

    assert b"'=HYPERLINK" in content
    imported = _parse_price_rows("precios.csv", content)
    assert imported[0]["Lista de precios"] == formula_like_name
