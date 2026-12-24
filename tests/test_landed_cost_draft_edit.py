# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#1752: editar un costo de importación actualiza el mismo borrador.

El enlace "Editar" apuntaba a la ruta de alta y un POST creaba otro documento.
La ruta `/import-landed-cost/<id>/edit` debe cargar el borrador, actualizarlo
en sitio (sin duplicar) y rechazar la edición de documentos aprobados.
"""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal

import pytest

from cacao_accounting import create_app
from cacao_accounting.config import configuracion
from cacao_accounting.document_flow.service import create_document_relation
from cacao_accounting.database import (
    CacaoConfig,
    CompanyParty,
    Currency,
    DocumentRelation,
    Entity,
    GLEntry,
    ImportLandedCost,
    ImportLandedCostCharge,
    ImportLandedCostItem,
    Party,
    PurchaseOrder,
    PurchaseOrderItem,
    Item,
    Modules,
    UOM,
    Roles,
    RolesUser,
    User,
    UserCompanyAccess,
    database,
)

FECHA = date(2026, 5, 15)


@pytest.fixture
def landed_cost_edit_scenario():
    """Compañía con un costo de importación en borrador y sus líneas."""
    app = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "WTF_CSRF_ENABLED": False,
            "TESTING": True,
            "MODO_ESCRITORIO": True,
        }
    )
    with app.app_context():
        database.create_all()
        database.session.add_all(
            [
                Modules(module="purchases", default=False, enabled=True),
                Currency(code="NIO", name="Córdoba", decimals=2, active=True, default=True),
                Entity(
                    code="cacao",
                    name="Cacao",
                    company_name="Cacao SA",
                    tax_id="J0001",
                    currency="NIO",
                    enabled=True,
                    status="default",
                ),
                User(
                    id="admin",
                    user="admin",
                    name="Admin",
                    password=b"x",
                    classification="admin",
                    active=True,
                    company="cacao",
                ),
                UOM(code="UND", name="Unidad", is_active=True),
            ]
        )
        database.session.flush()
        database.session.add(
            Item(
                code="ART01",
                name="Articulo importado",
                item_type="goods",
                is_stock_item=True,
                is_purchase_item=True,
                is_sale_item=True,
                default_uom="UND",
            )
        )
        database.session.add(UserCompanyAccess(user_id="admin", company_code="cacao"))
        rol = Roles(name="admin", note="admin")
        database.session.add(rol)
        database.session.flush()
        database.session.add(RolesUser(user_id="admin", role_id=rol.id, active=True))
        database.session.flush()
        proveedor = Party(code="PRV01", name="Proveedor import", is_supplier=True, is_active=True)
        database.session.add(proveedor)
        database.session.flush()
        database.session.add(CompanyParty(company="cacao", party_id=proveedor.id))
        database.session.flush()
        supplier_id = proveedor.id
        orden = PurchaseOrder(
            company="cacao",
            posting_date=FECHA,
            docstatus=1,
            document_no="PO-1752",
            supplier_id=proveedor.id,
            supplier_name=proveedor.name,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(orden)
        database.session.flush()
        database.session.add(
            PurchaseOrderItem(
                purchase_order_id=orden.id,
                item_code="ART01",
                item_name="Articulo importado",
                qty=Decimal("2"),
                qty_in_base_uom=Decimal("2"),
                uom="UND",
                rate=Decimal("100"),
                amount=Decimal("200"),
            )
        )
        database.session.flush()
        registro = ImportLandedCost(
            company="cacao",
            posting_date=FECHA,
            document_date=FECHA,
            document_type="import_landed_cost",
            allocation_method="by_value",
            purchase_order_id=orden.id,
            supplier_id=proveedor.id,
            supplier_name="Proveedor import",
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            docstatus=0,
        )
        database.session.add(registro)
        database.session.flush()
        database.session.add(
            ImportLandedCostItem(
                import_landed_cost_id=registro.id,
                item_code="ART01",
                item_name="Articulo importado",
                qty=Decimal("1"),
                uom="UND",
                rate=Decimal("100"),
                amount=Decimal("100"),
                base_amount=Decimal("100"),
            )
        )
        database.session.add(
            ImportLandedCostCharge(
                import_landed_cost_id=registro.id,
                concept="Flete",
                amount=Decimal("10"),
                charge_type="charge",
                accounting_treatment="capitalizable_inventory_cost",
                supplier_id=supplier_id,
                support_reference="SOPORTE-1752",
            )
        )
        database.session.flush()
        orden_linea = database.session.execute(
            database.select(PurchaseOrderItem).filter_by(purchase_order_id=orden.id)
        ).scalar_one()
        landed_linea = database.session.execute(
            database.select(ImportLandedCostItem).filter_by(import_landed_cost_id=registro.id)
        ).scalar_one()
        create_document_relation(
            source_type="purchase_order",
            source_id=orden.id,
            source_item_id=orden_linea.id,
            target_type="import_landed_cost",
            target_id=registro.id,
            target_item_id=landed_linea.id,
            qty=Decimal("1"),
            qty_in_base_uom=Decimal("1"),
            uom="UND",
            rate=Decimal("100"),
            amount=Decimal("100"),
        )
        database.session.commit()
        landed_id = registro.id
        landed_version = registro.version
        order_id = orden.id
        order_line_id = orden_linea.id
    yield app, {
        "landed": landed_id,
        "version": landed_version,
        "order": order_id,
        "order_line": order_line_id,
        "supplier": supplier_id,
    }
    with app.app_context():
        database.session.remove()
        database.engine.dispose()


def _client(application):
    """Cliente autenticado contra la app aislada del escenario."""
    client = application.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = "admin"
        session["_fresh"] = True
    return client


def test_nuevo_expediente_ofrece_orden_o_factura_como_origen(landed_cost_edit_scenario):
    """Opening the new form offers the approved order and invoice sources."""
    application, _ids = landed_cost_edit_scenario
    response = _client(application).get("/buying/import-landed-cost/new")

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert 'name="from_order"' in html
    assert 'name="from_invoice"' in html
    assert 'name="from_receipt"' not in html
    assert _transaction_config(html)["initialHeader"]["currency"] == "NIO"


def test_orden_muestra_estimados_concepto_y_moneda(landed_cost_edit_scenario):
    """The order detail presents informative estimates without exposing JSON."""
    application, _ids = landed_cost_edit_scenario
    with application.app_context():
        order = PurchaseOrder(
            company="cacao",
            posting_date=FECHA,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            docstatus=0,
            landed_cost_estimates_json='[{"concept":"Flete marítimo","amount":"120.50","currency":"NIO"}]',
        )
        database.session.add(order)
        database.session.commit()
        order_id = order.id

    response = _client(application).get(f"/buying/purchase-order/{order_id}")
    html = response.get_data(as_text=True)
    assert response.status_code == 200
    assert "Flete marítimo" in html
    assert "NIO 120.50" in html
    assert "&quot;concept&quot;" not in html


def test_detalle_compara_presupuesto_sin_confirmar_borrador(landed_cost_edit_scenario):
    """A draft displays its budget without treating draft charges as confirmed."""
    application, ids = landed_cost_edit_scenario
    with application.app_context():
        order = database.session.get(PurchaseOrder, ids["order"])
        order.landed_cost_estimates_json = '[{"concept":"Flete","amount":"80","currency":"NIO"}]'
        database.session.commit()

    response = _client(application).get(f"/buying/import-landed-cost/{ids['landed']}")

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "Presupuesto, confirmado y facturado" in html
    assert "NIO 80.00" in html
    assert "NIO 0.00" in html


def test_detalle_expone_acciones_de_recepcion_y_factura(landed_cost_edit_scenario):
    """An approved shipment offers both downstream documents from its detail."""
    application, ids = landed_cost_edit_scenario
    with application.app_context():
        registro = database.session.get(ImportLandedCost, ids["landed"])
        registro.docstatus = 1
        database.session.commit()

    html = _client(application).get(f"/buying/import-landed-cost/{ids['landed']}").get_data(as_text=True)

    assert f"/buying/import-landed-cost/{ids['landed']}/invoice" in html
    assert f"from_landed_cost={ids['landed']}" in html


def test_factura_nueva_precarga_la_fecha_de_hoy(landed_cost_edit_scenario):
    """The charge invoice screen opens with an explicit, editable posting date."""
    application, ids = landed_cost_edit_scenario
    with application.app_context():
        registro = database.session.get(ImportLandedCost, ids["landed"])
        registro.docstatus = 1
        database.session.commit()

    html = _client(application).get(f"/buying/import-landed-cost/{ids['landed']}/invoice").get_data(as_text=True)
    assert f'id="posting_date" value="{date.today().isoformat()}"' in html


def test_edicion_regenera_relaciones_con_las_lineas_nuevas(landed_cost_edit_scenario):
    """La ruta revierte relaciones anteriores y enlaza las líneas actualizadas."""
    application, ids = landed_cost_edit_scenario
    with application.app_context():
        anterior = database.session.execute(
            database.select(ImportLandedCostItem).filter_by(import_landed_cost_id=ids["landed"])
        ).scalar_one()
        relaciones_antes = (
            database.session.execute(
                database.select(DocumentRelation).filter_by(
                    target_type="import_landed_cost", target_id=ids["landed"], status="active"
                )
            )
            .scalars()
            .all()
        )
        assert relaciones_antes
        assert {rel.target_item_id for rel in relaciones_antes} == {anterior.id}
        anterior_id = anterior.id

    form = {
        "version": str(ids["version"]),
        "company": "cacao",
        "posting_date": FECHA.isoformat(),
        "allocation_method": "by_quantity",
        "remarks": "Líneas regeneradas",
        "item_item_code_0": "ART01",
        "item_item_name_0": "Articulo importado",
        "item_qty_0": "2",
        "item_uom_0": "UND",
        "item_rate_0": "100",
        "item_amount_0": "200",
        "item_source_type_0": "purchase_order",
        "item_source_id_0": ids["order"],
        "item_source_item_id_0": ids["order_line"],
        "charge_concept_0": "Flete",
        "charge_type_0": "charge",
        "charge_amount_0": "20",
        "charge_accounting_treatment_0": "capitalizable_inventory_cost",
        "charge_supplier_id_0": ids["supplier"],
        "charge_support_reference_0": "SOPORTE-1752",
    }
    response = _client(application).post(f"/buying/import-landed-cost/{ids['landed']}/edit", data=form)
    assert response.status_code == 302
    with application.app_context():
        nuevas = (
            database.session.execute(database.select(ImportLandedCostItem).filter_by(import_landed_cost_id=ids["landed"]))
            .scalars()
            .all()
        )
        relaciones = (
            database.session.execute(
                database.select(DocumentRelation).filter_by(target_type="import_landed_cost", target_id=ids["landed"])
            )
            .scalars()
            .all()
        )
        nuevas_ids = {item.id for item in nuevas}
        relaciones_activas = [relation for relation in relaciones if relation.status == "active"]
        relaciones_revertidas = [relation for relation in relaciones if relation.status == "reverted"]
        assert len(relaciones_activas) == 1
        assert {rel.target_item_id for rel in relaciones_activas} == nuevas_ids
        assert all(rel.target_item_id != anterior_id for rel in relaciones_activas)
        assert any(rel.target_item_id == anterior_id for rel in relaciones_revertidas)
        assert sum(item.qty for item in nuevas) == Decimal("2")


def test_edicion_muestra_referencia_original_de_cada_linea(landed_cost_edit_scenario):
    """The browser receives the source identity needed to preserve provenance."""
    application, ids = landed_cost_edit_scenario
    response = _client(application).get(f"/buying/import-landed-cost/{ids['landed']}/edit")

    assert response.status_code == 200
    lines = _transaction_config(response.get_data(as_text=True))["initialLines"]
    assert len(lines) == 1
    assert lines[0]["source_type"] == "purchase_order"
    assert lines[0]["source_id"] == ids["order"]
    assert lines[0]["source_item_id"] == ids["order_line"]


def test_edicion_http_actualiza_el_mismo_documento(landed_cost_edit_scenario):
    """El POST por la ruta real actualiza el borrador sin duplicarlo."""
    application, ids = landed_cost_edit_scenario
    client = _client(application)
    form = {
        "version": str(ids["version"]),
        "company": "cacao",
        "posting_date": FECHA.isoformat(),
        "allocation_method": "by_quantity",
        "remarks": "Editado por HTTP",
        "item_item_code_0": "ART01",
        "item_item_name_0": "Articulo importado",
        "item_qty_0": "2",
        "item_uom_0": "UND",
        "item_rate_0": "100",
        "item_amount_0": "200",
        "item_source_type_0": "purchase_order",
        "item_source_id_0": ids["order"],
        "item_source_item_id_0": ids["order_line"],
        "charge_concept_0": "Flete",
        "charge_type_0": "charge",
        "charge_amount_0": "20",
        "charge_accounting_treatment_0": "capitalizable_inventory_cost",
        "charge_supplier_id_0": ids["supplier"],
        "charge_support_reference_0": "SOPORTE-1752",
    }

    response = client.post(f"/buying/import-landed-cost/{ids['landed']}/edit", data=form)

    assert response.status_code == 302
    with application.app_context():
        documentos = database.session.execute(database.select(ImportLandedCost)).scalars().all()
        assert len(documentos) == 1
        actualizado = documentos[0]
        assert actualizado.id == ids["landed"]
        assert actualizado.allocation_method == "by_quantity"
        assert actualizado.remarks == "Editado por HTTP"
        linea = database.session.execute(
            database.select(ImportLandedCostItem).filter_by(import_landed_cost_id=ids["landed"])
        ).scalar_one()
        cargo = database.session.execute(
            database.select(ImportLandedCostCharge).filter_by(import_landed_cost_id=ids["landed"])
        ).scalar_one()
        assert (linea.qty, linea.rate, linea.amount, linea.base_amount) == (
            Decimal("2"),
            Decimal("100"),
            Decimal("200"),
            Decimal("200"),
        )
        assert (cargo.amount, cargo.base_amount) == (Decimal("20"), Decimal("20"))
        assert cargo.allocation_method is None
        assert actualizado.grand_total == Decimal("220")
        assert actualizado.total_inventory_value == Decimal("220")


def test_edicion_http_conserva_metodo_de_prorrateo_por_cargo(landed_cost_edit_scenario):
    """El GET serializa el método por cargo y el POST lo conserva al recrear los cargos."""
    application, ids = landed_cost_edit_scenario
    with application.app_context():
        cargo = database.session.execute(
            database.select(ImportLandedCostCharge).filter_by(import_landed_cost_id=ids["landed"])
        ).scalar_one()
        cargo.allocation_method = "by_current_value"
        database.session.commit()

    client = _client(application)
    response = client.get(f"/buying/import-landed-cost/{ids['landed']}/edit")
    assert response.status_code == 200
    assert '<option value="by_current_value" selected>Por Valor Corriente</option>' in response.get_data(as_text=True)

    form = {
        "version": str(ids["version"]),
        "company": "cacao",
        "posting_date": FECHA.isoformat(),
        "allocation_method": "by_quantity",
        "remarks": "Round-trip del método por cargo",
        "item_item_code_0": "ART01",
        "item_item_name_0": "Articulo importado",
        "item_qty_0": "2",
        "item_uom_0": "UND",
        "item_rate_0": "100",
        "item_amount_0": "200",
        "item_source_type_0": "purchase_order",
        "item_source_id_0": ids["order"],
        "item_source_item_id_0": ids["order_line"],
        "charge_concept_0": "Flete",
        "charge_type_0": "charge",
        "charge_amount_0": "20",
        "charge_allocation_method_0": "by_current_value",
        "charge_accounting_treatment_0": "capitalizable_inventory_cost",
        "charge_supplier_id_0": ids["supplier"],
        "charge_support_reference_0": "SOPORTE-1752",
    }

    post = client.post(f"/buying/import-landed-cost/{ids['landed']}/edit", data=form)

    assert post.status_code == 302
    with application.app_context():
        actualizado = database.session.get(ImportLandedCost, ids["landed"])
        cargo = database.session.execute(
            database.select(ImportLandedCostCharge).filter_by(import_landed_cost_id=ids["landed"])
        ).scalar_one()
        assert actualizado.allocation_method == "by_quantity"
        assert cargo.allocation_method == "by_current_value"


def test_edicion_http_rechaza_documento_aprobado(landed_cost_edit_scenario):
    """La ruta real no muta un costo de importación aprobado."""
    application, ids = landed_cost_edit_scenario
    with application.app_context():
        registro = database.session.get(ImportLandedCost, ids["landed"])
        registro.docstatus = 1
        registro.remarks = "Aprobado"
        database.session.commit()

    client = _client(application)
    form = {
        "version": str(ids["version"]),
        "company": "cacao",
        "posting_date": FECHA.isoformat(),
        "allocation_method": "by_quantity",
        "remarks": "No debe aplicarse",
    }
    response = client.post(f"/buying/import-landed-cost/{ids['landed']}/edit", data=form)

    assert response.status_code == 302
    with application.app_context():
        actual = database.session.get(ImportLandedCost, ids["landed"])
        assert actual.docstatus == 1
        assert actual.remarks == "Aprobado"
        assert actual.allocation_method == "by_value"


def _transaction_config(html: str) -> dict:
    """Extrae el JSON entregado a ``transactionForm`` desde la página."""
    marker = "transactionForm("
    inicio = html.index(marker) + len(marker)
    profundidad = 0
    for indice in range(inicio, len(html)):
        caracter = html[indice]
        if caracter == "{":
            profundidad += 1
        elif caracter == "}":
            profundidad -= 1
            if profundidad == 0:
                return json.loads(html[inicio : indice + 1])
    raise AssertionError("No se encontró la configuración del formulario")


def test_la_pantalla_de_edicion_se_traduce_al_ingles(landed_cost_edit_scenario):
    """QA3 #1752: las cadenas nuevas del editor usan el catálogo inglés."""
    application, ids = landed_cost_edit_scenario
    with application.app_context():
        database.session.add(CacaoConfig(key="SETUP_LANGUAGE", value="en"))
        database.session.commit()
    client = _client(application)

    response = client.get(f"/buying/import-landed-cost/{ids['landed']}/edit")

    cuerpo = response.get_data(as_text=True)
    assert response.status_code == 200
    assert "Edit Import Landed Cost" in cuerpo
    assert "Document:" in cuerpo
    assert "Documento:" not in cuerpo
    config = _transaction_config(cuerpo)
    etiquetas = {columna["key"]: columna["label"] for columna in config["columns"]}
    assert etiquetas == {
        "item_code": "Item",
        "item_name": "Name",
        "qty": "Quantity",
        "uom": "UOM",
        "rate": "Rate",
        "amount": "Amount",
    }


def test_descartar_estimado_conserva_original_y_motivo(landed_cost_edit_scenario):
    """Discarding an estimate keeps its amount and records the reason."""
    application, ids = landed_cost_edit_scenario
    with application.app_context():
        order = database.session.get(PurchaseOrder, ids["order"])
        order.landed_cost_estimates_json = '[{"concept":"Flete","amount":"80","currency":"NIO"}]'
        database.session.commit()

    response = _client(application).post(
        f"/buying/purchase-order/{ids['order']}/landed-cost-estimate/0/discard",
        data={"reason": "No se incurrió"},
    )

    assert response.status_code == 302
    with application.app_context():
        order = database.session.get(PurchaseOrder, ids["order"])
        assert json.loads(order.landed_cost_estimates_json) == [
            {"concept": "Flete", "amount": "80", "currency": "NIO", "discarded": True, "discard_reason": "No se incurrió"}
        ]
    html = _client(application).get(f"/buying/purchase-order/{ids['order']}").get_data(as_text=True)
    assert "Descartado" in html
    assert "No se incurrió" in html


def test_descartar_estimado_en_orden_aprobada_sin_romper_inmutabilidad(landed_cost_edit_scenario):
    """#2801: el descarte informativo tras aprobar no genera asientos ni abre edición financiera."""
    application, ids = landed_cost_edit_scenario
    application.config["INTERNAL_CONTROLS_ENFORCE"] = True
    from cacao_accounting.internal_control_service import landed_cost_estimate_discard_scope

    with application.app_context():
        order = database.session.get(PurchaseOrder, ids["order"])
        with landed_cost_estimate_discard_scope(str(order.id)):
            order.landed_cost_estimates_json = '[{"concept":"Seguro","amount":"40","currency":"NIO"}]'
            database.session.commit()

    response = _client(application).post(
        f"/buying/purchase-order/{ids['order']}/landed-cost-estimate/0/discard",
        data={"reason": "Póliza no contratada"},
    )

    assert response.status_code == 302
    with application.app_context():
        order = database.session.get(PurchaseOrder, ids["order"])
        assert json.loads(order.landed_cost_estimates_json) == [
            {
                "concept": "Seguro",
                "amount": "40",
                "currency": "NIO",
                "discarded": True,
                "discard_reason": "Póliza no contratada",
            }
        ]
        assert database.session.execute(database.select(GLEntry)).all() == []
        order.grand_total = Decimal("999")
        with pytest.raises(ValueError, match="inmutables"):
            database.session.flush()
        database.session.rollback()
