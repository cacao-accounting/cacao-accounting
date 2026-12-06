# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Pruebas del catálogo comercial genérico para plugins de eCommerce."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from cacao_accounting.database import (
    EcommerceProductGroup,
    ExchangeRate,
    Item,
    ItemPrice,
    ItemProperty,
    ItemUOMConversion,
    PriceList,
    StockBin,
    UOM,
    Warehouse,
    database,
)
from cacao_accounting.ecommerce_catalog import (
    CatalogError,
    CatalogNotFound,
    CatalogScopeError,
    delete_catalog_group,
    get_catalog_availability,
    get_catalog_group,
    get_catalog_item,
    get_catalog_price,
    list_catalog_groups,
    list_catalog_items,
    normalize_catalog_code,
    remove_catalog_group_member,
    save_catalog_group,
    save_item_properties,
    validate_catalog_scope,
)


def _crear_item(code: str, *, name: str | None = None, **extra) -> Item:
    """Crea un artículo vendible de prueba con la UOM base del escenario."""
    values = {
        "code": code,
        "name": name or code,
        "item_type": "goods",
        "is_stock_item": True,
        "default_uom": "UND",
    }
    values.update(extra)
    item = Item(**values)
    database.session.add(item)
    database.session.flush()
    return item


def _propiedad(code: str, nombre: str) -> dict[str, str]:
    """Construye una propiedad textual con código y etiqueta explícitos."""
    return {"property_code": code, "value_code": nombre, "display_value": nombre}


def test_get_catalog_item_expone_propiedades_y_ambito(entorno_contable) -> None:
    """El artículo devuelve sus datos base y propiedades sin alterar la etiqueta."""
    save_item_properties(
        "ART01",
        [
            _propiedad("Color", "Negro"),
            {"property_code": "size", "value_code": "M", "display_value": "Mediana"},
        ],
    )

    item = get_catalog_item("cacao", "ART01")

    assert item.code == "ART01"
    assert item.default_uom == "UND"
    assert item.is_sale_item is True
    assert {prop.property_code: prop.value_code for prop in item.properties} == {
        "color": "negro",
        "size": "m",
    }
    assert {prop.property_code: prop.display_value for prop in item.properties}["size"] == "Mediana"

    with pytest.raises(CatalogScopeError):
        get_catalog_item("no-existe", "ART01")
    with pytest.raises(CatalogNotFound):
        get_catalog_item("cacao", "NO-EXISTE")


def test_list_catalog_items_filtra_pagina_y_busca(entorno_contable) -> None:
    """El listado respeta elegibilidad de venta, búsqueda y paginación estable."""
    _crear_item("ZZ-02", name="Camiseta Azul")
    _crear_item("ZZ-01", name="Camiseta Roja")
    _crear_item("SRV-01", name="Servicio", item_type="service", is_stock_item=False, is_sale_item=False)

    primera_pagina, total = list_catalog_items("cacao", page=1, per_page=2, sale_only=True)
    segunda_pagina, _ = list_catalog_items("cacao", page=2, per_page=2, sale_only=True)
    buscados, total_busqueda = list_catalog_items("cacao", search="Camiseta Azul")

    assert total == 3
    assert [item.code for item in primera_pagina] == ["ART01", "ZZ-01"]
    assert [item.code for item in segunda_pagina] == ["ZZ-02"]
    assert total_busqueda == 1
    assert buscados[0].code == "ZZ-02"

    with pytest.raises(CatalogError):
        list_catalog_items("cacao", page=0)
    with pytest.raises(CatalogError):
        list_catalog_items("cacao", per_page=0)


def test_save_catalog_group_persiste_ejes_y_miembros(entorno_contable) -> None:
    """Un grupo conserva el orden de ejes y los valores por SKU."""
    _crear_item("CAM-NEG-M")
    _crear_item("CAM-NEG-L")
    save_item_properties("CAM-NEG-M", [_propiedad("Color", "Negro"), _propiedad("Size", "M")])
    save_item_properties("CAM-NEG-L", [_propiedad("Color", "Negro"), _propiedad("Size", "L")])

    group = save_catalog_group(
        "cacao",
        "camiseta-basica",
        "Camiseta básica",
        ["Size", "Color"],
        [
            {"item_code": "CAM-NEG-M"},
            {"item_code": "CAM-NEG-L"},
        ],
    )

    assert group.code == "camiseta-basica"
    assert group.axes == ("size", "color")
    assert [(member.item.code, dict(member.values)) for member in group.members] == [
        ("CAM-NEG-L", {"size": "l", "color": "negro"}),
        ("CAM-NEG-M", {"size": "m", "color": "negro"}),
    ]

    listados, total = list_catalog_groups("cacao")
    assert total == 1
    assert listados[0].code == "camiseta-basica"
    assert get_catalog_group("cacao", "CAMISETA-BASICA").id == group.id

    # Una misma combinación de valores no puede repetirse dentro del grupo.
    _crear_item("CAM-NEG-M2")
    save_item_properties("CAM-NEG-M2", [_propiedad("Color", "Negro"), _propiedad("Size", "M")])
    with pytest.raises(CatalogError) as duplicated:
        save_catalog_group(
            "cacao",
            "camiseta-basica",
            "Camiseta básica",
            ["color", "size"],
            [{"item_code": "CAM-NEG-M"}, {"item_code": "CAM-NEG-M2"}],
        )
    assert duplicated.value.code == "combination_duplicate"


def test_save_catalog_group_rechaza_miembros_incompletos_y_repetidos(entorno_contable) -> None:
    """La composición exige propiedades completas y un solo grupo por SKU y compañía."""
    _crear_item("SIN-SIZE")
    save_item_properties("SIN-SIZE", [_propiedad("Color", "Negro")])
    with pytest.raises(CatalogError) as incomplete:
        save_catalog_group(
            "cacao",
            "grupo-incompleto",
            "Grupo incompleto",
            ["color", "size"],
            [{"item_code": "SIN-SIZE"}],
        )
    assert incomplete.value.code == "member_incomplete"

    _crear_item("CAM-A")
    save_item_properties("CAM-A", [_propiedad("Color", "Negro"), _propiedad("Size", "M")])
    save_catalog_group("cacao", "grupo-a", "Grupo A", ["color", "size"], [{"item_code": "CAM-A"}])
    with pytest.raises(CatalogError) as conflict:
        save_catalog_group("cacao", "grupo-b", "Grupo B", ["color", "size"], [{"item_code": "CAM-A"}])
    assert conflict.value.code == "member_conflict"

    # La exclusividad de membresía se evalúa por compañía, no globalmente.
    alpha = save_catalog_group("alpha", "grupo-alpha", "Grupo Alpha", ["color", "size"], [{"item_code": "CAM-A"}])
    assert alpha.members[0].item.code == "CAM-A"
    assert get_catalog_group("cacao", "grupo-a").members[0].item.code == "CAM-A"


def test_save_catalog_group_reemplaza_contenido_y_retira_miembro(entorno_contable) -> None:
    """Editar un grupo elimina ejes/miembros anteriores sin tocar los artículos."""
    for code, color, size in (
        ("TXT-NEG-M", "Negro", "M"),
        ("TXT-NEG-L", "Negro", "L"),
        ("TXT-BLA-M", "Blanco", "M"),
    ):
        _crear_item(code)
        save_item_properties(code, [_propiedad("Color", color), _propiedad("Size", size)])

    save_catalog_group(
        "cacao",
        "textil",
        "Textil",
        ["color", "size"],
        [{"item_code": "TXT-NEG-M"}, {"item_code": "TXT-NEG-L"}],
    )
    reducido = remove_catalog_group_member("cacao", "textil", "TXT-NEG-M")
    assert [member.item.code for member in reducido.members] == ["TXT-NEG-L"]

    actualizado = save_catalog_group(
        "cacao",
        "textil",
        "Textil actualizado",
        ["color"],
        [{"item_code": "TXT-BLA-M"}],
    )
    assert actualizado.name == "Textil actualizado"
    assert actualizado.axes == ("color",)
    assert [member.item.code for member in actualizado.members] == ["TXT-BLA-M"]
    assert database.session.execute(database.select(Item).filter_by(code="TXT-NEG-M")).scalar_one_or_none() is not None

    delete_catalog_group("cacao", "textil")
    with pytest.raises(CatalogNotFound):
        get_catalog_group("cacao", "textil")
    assert database.session.execute(database.select(Item).filter_by(code="TXT-BLA-M")).scalar_one_or_none() is not None


def test_catalog_price_resuelve_lista_uom_cantidad_y_moneda(entorno_contable) -> None:
    """El precio exige lista explícita y convierte moneda solo con tasa vigente."""
    price_list = PriceList(
        name="Lista pública",
        currency="NIO",
        company="cacao",
        is_selling=True,
        is_active=True,
        is_default=True,
    )
    database.session.add(price_list)
    database.session.flush()
    database.session.add_all(
        [
            ItemPrice(item_code="ART01", price_list_id=price_list.id, price=Decimal("100.0000")),
            ItemPrice(
                item_code="ART01",
                price_list_id=price_list.id,
                uom="UND",
                price=Decimal("95.0000"),
                min_qty=Decimal("10"),
            ),
        ]
    )
    database.session.flush()

    _crear_item("SIN-PRECIO")
    simple = get_catalog_price("cacao", price_list.id, "ART01", qty=1, uom="UND", pricing_date=date(2026, 5, 10))
    assert simple.price == Decimal("100.0000")
    assert simple.currency == "NIO"

    por_volumen = get_catalog_price("cacao", price_list.id, "ART01", qty=10, uom="UND", pricing_date=date(2026, 5, 10))
    assert por_volumen.price == Decimal("95.0000")

    en_dolares = get_catalog_price(
        "cacao",
        price_list.id,
        "ART01",
        qty=1,
        uom="UND",
        pricing_date=date(2026, 5, 10),
        currency="USD",
    )
    assert en_dolares.currency == "USD"
    assert en_dolares.price == Decimal("2.73972600")

    database.session.execute(
        database.delete(ExchangeRate).where(ExchangeRate.origin == "NIO", ExchangeRate.destination == "USD")
    )
    database.session.execute(
        database.delete(ExchangeRate).where(ExchangeRate.origin == "USD", ExchangeRate.destination == "NIO")
    )
    with pytest.raises(CatalogError) as missing_rate:
        get_catalog_price(
            "cacao",
            price_list.id,
            "ART01",
            qty=1,
            uom="UND",
            pricing_date=date(2026, 5, 10),
            currency="USD",
        )
    assert missing_rate.value.code == "price_currency_unavailable"

    with pytest.raises(CatalogError) as missing:
        get_catalog_price("cacao", price_list.id, "SIN-PRECIO", qty=1, uom="CAJA", pricing_date=date(2026, 5, 10))
    assert missing.value.code == "price_missing"

    otra_lista = PriceList(name="Lista alpha", currency="USD", company="alpha", is_selling=True, is_active=True)
    database.session.add(otra_lista)
    database.session.flush()
    with pytest.raises(CatalogScopeError):
        get_catalog_price("cacao", otra_lista.id, "ART01")

    inactiva = PriceList(name="Inactiva", currency="NIO", company="cacao", is_selling=False, is_active=True)
    database.session.add(inactiva)
    database.session.flush()
    with pytest.raises(CatalogError) as inactive:
        get_catalog_price("cacao", inactiva.id, "ART01")
    assert inactive.value.code == "price_list_inactive"


def test_catalog_availability_convierte_uom_y_aisla_bodega(entorno_contable) -> None:
    """La disponibilidad usa StockBin oficial y la conversión de UOM existente."""
    database.session.add(UOM(code="CAJA", name="Caja"))
    database.session.flush()
    database.session.add(
        ItemUOMConversion(
            item_code="ART01",
            from_uom="CAJA",
            to_uom="UND",
            conversion_factor=Decimal("12"),
        )
    )
    database.session.add(
        StockBin(
            company="cacao",
            item_code="ART01",
            warehouse="BOD01",
            actual_qty=Decimal("24"),
            reserved_qty=Decimal("6"),
        )
    )
    database.session.flush()

    disponible = get_catalog_availability("cacao", "BOD01", "ART01", uom="CAJA")
    assert disponible.managed is True
    assert disponible.uom == "CAJA"
    assert disponible.actual_qty == Decimal("2")
    assert disponible.reserved_qty == Decimal("0.5")
    assert disponible.available_qty == Decimal("1.5")

    base = get_catalog_availability("cacao", "BOD01", "ART01")
    assert base.uom == "UND"
    assert base.available_qty == Decimal("18")

    with pytest.raises(CatalogScopeError):
        get_catalog_availability("alpha", "BOD01", "ART01")

    _crear_item("SERVICIO", item_type="service", is_stock_item=False)
    no_gestionado = get_catalog_availability("cacao", "BOD01", "SERVICIO", uom="UND")
    assert no_gestionado.managed is False
    assert no_gestionado.available_qty == Decimal("0")


def test_validate_catalog_scope_exige_lista_y_bodega_de_la_compania(entorno_contable) -> None:
    """La conexión de un plugin no puede apuntar a ámbitos de otra compañía."""
    entidad = validate_catalog_scope("cacao")
    assert entidad.code == "cacao"

    price_list = PriceList(
        name="Lista pública",
        currency="NIO",
        company="cacao",
        is_selling=True,
        is_active=True,
    )
    database.session.add(price_list)
    database.session.flush()

    validate_catalog_scope("cacao", price_list_id=price_list.id, warehouse_code="BOD01")

    with pytest.raises(CatalogError) as missing_list:
        validate_catalog_scope("cacao", price_list_id="NO-EXISTE")
    assert missing_list.value.code == "not_found"

    with pytest.raises(CatalogScopeError):
        validate_catalog_scope("alpha", price_list_id=price_list.id)

    database.session.add(Warehouse(company="cacao", code="BOD-INACTIVA", name="Bodega inactiva", is_active=False))
    database.session.flush()
    with pytest.raises(CatalogError) as inactive:
        validate_catalog_scope("cacao", warehouse_code="BOD-INACTIVA")
    assert inactive.value.code == "warehouse_inactive"


def test_catalog_availability_sin_stock_bin_informa_cero(entorno_contable) -> None:
    """Un SKU gestionado sin fila de existencia se publica en cero, no falla."""
    disponible = get_catalog_availability("cacao", "BOD01", "ART01")
    assert disponible.managed is True
    assert disponible.available_qty == Decimal("0")

    with pytest.raises(CatalogError):
        list_catalog_items("cacao", page="uno")
    with pytest.raises(CatalogError) as required:
        normalize_catalog_code("")
    assert required.value.code == "catalog_error"


def test_save_item_properties_reemplaza_y_rechaza_duplicados(entorno_contable) -> None:
    """Las propiedades se reemplazan completas y no admiten códigos repetidos."""
    guardadas = save_item_properties("ART01", [_propiedad("Color", "Negro"), _propiedad("Material", "Algodón")])
    assert {prop.property_code for prop in guardadas} == {"color", "material"}

    reemplazadas = save_item_properties("ART01", [_propiedad("color", "Blanco")])
    assert len(reemplazadas) == 1
    filas = database.session.query(ItemProperty).filter_by(item_code="ART01").all()
    assert [(fila.property_code, fila.value_code) for fila in filas] == [("color", "blanco")]

    with pytest.raises(CatalogError) as duplicated:
        save_item_properties("ART01", [_propiedad("color", "Negro"), _propiedad("Color", "Blanco")])
    assert duplicated.value.code == "property_duplicate"

    with pytest.raises(CatalogNotFound):
        save_item_properties("NO-EXISTE", [_propiedad("color", "Negro")])


def test_catalog_group_code_es_unico_por_compania(entorno_contable) -> None:
    """El código del grupo se normaliza y no se reutiliza en otra compañía."""
    _crear_item("UNICO-A")
    save_item_properties("UNICO-A", [_propiedad("color", "Negro")])
    save_catalog_group("cacao", "Grupo Único", "Único", ["color"], [{"item_code": "UNICO-A"}])

    grupos = database.session.query(EcommerceProductGroup).all()
    assert [grupo.code for grupo in grupos] == ["grupo único"]

    _crear_item("UNICO-B")
    save_item_properties("UNICO-B", [_propiedad("color", "Blanco")])
    alpha = save_catalog_group("alpha", "grupo único", "Único", ["color"], [{"item_code": "UNICO-B"}])
    assert alpha.code == "grupo único"
    assert alpha.company == "alpha"
    cacao = get_catalog_group("cacao", "GRUPO ÚNICO")
    alpha_por_codigo = get_catalog_group("alpha", "Grupo Único")
    assert cacao.id != alpha_por_codigo.id == alpha.id
    assert cacao.members[0].item.code == "UNICO-A"
    assert alpha_por_codigo.members[0].item.code == "UNICO-B"
