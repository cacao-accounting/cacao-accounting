# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2782: cada cargo de importación conserva su moneda, tasa y trazabilidad."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from cacao_accounting.accounting_engine.document_builders import _charge_amount_at_rate
from cacao_accounting.approval_engine import approved_execution
from cacao_accounting.compras.services import (
    _capitalizable_landed_cost_charge_total,
    _landed_cost_charge_in_document_currency,
    _landed_cost_charge_total,
    _save_import_landed_cost_charges,
    compare_landed_cost_amounts,
    effective_charge_currency,
)
from cacao_accounting.contabilidad.posting_service import post_purchase_receipt
from cacao_accounting.database import (
    Accounts,
    Book,
    CompanyDefaultAccount,
    CompanyParty,
    Currency,
    DocumentRelation,
    ExchangeRate,
    GLEntry,
    ImportLandedCost,
    ImportLandedCostCharge,
    ImportLandedCostItem,
    Item,
    LandedCostAllocation,
    Party,
    PurchaseInvoice,
    PurchaseInvoiceItem,
    PurchaseOrder,
    PurchaseOrderItem,
    PurchaseReceipt,
    PurchaseReceiptItem,
    StockBin,
    StockValuationLayer,
    UOM,
    User,
    Warehouse,
    WarehouseCompanyAccount,
    database,
)
from cacao_accounting.internal_control_service import audit_actor

FECHA_OC = date(2026, 5, 10)
FECHA_ILC = date(2026, 5, 12)
FECHA_RECEPCION = date(2026, 5, 15)

pytestmark = pytest.mark.database


def _sembrar_monedas_y_tasas() -> None:
    """Registra EUR y las tasas históricas del caso LC-007."""
    if database.session.execute(select(Currency).filter_by(code="EUR")).scalar_one_or_none() is None:
        database.session.add(Currency(code="EUR", name="Euro", decimals=2, active=True))
    database.session.add_all(
        [
            ExchangeRate(origin="USD", destination="NIO", rate=Decimal("36.50"), date=FECHA_OC),
            ExchangeRate(origin="USD", destination="NIO", rate=Decimal("36.90"), date=FECHA_ILC),
            ExchangeRate(origin="EUR", destination="NIO", rate=Decimal("40.50"), date=FECHA_ILC),
            ExchangeRate(origin="EUR", destination="USD", rate=Decimal("1.097560976"), date=FECHA_ILC),
        ]
    )
    database.session.flush()


def _sembrar_cuentas_y_servicio(sufijo: str):
    """Prepara cuentas de inventario/puente y un servicio de compra."""
    defaults = database.session.execute(select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
    pending = Accounts(
        entity="cacao",
        code=f"LCP{sufijo}",
        name="Costos de importación pendientes",
        classification="liability",
        account_type="bridge",
        active=True,
        enabled=True,
        group=False,
    )
    goods_bridge = Accounts(
        entity="cacao",
        code=f"GRN{sufijo}",
        name="Bienes recibidos pendientes",
        classification="liability",
        account_type="bridge",
        active=True,
        enabled=True,
        group=False,
    )
    inventory = Accounts(
        entity="cacao",
        code=f"LCI{sufijo}",
        name="Inventario importado",
        classification="asset",
        account_type="stock",
        active=True,
        enabled=True,
        group=False,
    )
    database.session.add_all([pending, goods_bridge, inventory])
    database.session.flush()
    defaults.landed_cost_pending_account_id = pending.id
    defaults.bridge_account_id = goods_bridge.id

    unit = database.session.execute(select(UOM).filter_by(code="UND")).scalar_one()
    service = Item(
        code=f"SVC{sufijo}",
        name=f"Flete {sufijo}",
        item_type="service",
        is_stock_item=False,
        is_purchase_item=True,
        default_uom=unit.code,
        is_active=True,
    )
    database.session.add(service)
    warehouse = database.session.execute(select(Warehouse).filter_by(company="cacao", code="BOD01")).scalar_one()
    mapping = database.session.execute(
        select(WarehouseCompanyAccount).filter_by(company="cacao", warehouse_code=warehouse.code)
    ).scalar_one_or_none()
    if mapping is None:
        database.session.add(
            WarehouseCompanyAccount(
                company="cacao",
                warehouse_code=warehouse.code,
                inventory_account_id=inventory.id,
                is_active=True,
            )
        )
    else:
        mapping.inventory_account_id = inventory.id
        mapping.is_active = True
    return service, pending, inventory, warehouse


def _orden_y_expediente(sufijo: str, *, post_date: date = FECHA_ILC):
    """Crea una OC USD 10.000 aprobada y un expediente de importación USD."""
    _sembrar_monedas_y_tasas()
    supplier = database.session.execute(select(Party).filter_by(code="PRV001")).scalar_one()
    if (
        database.session.execute(select(CompanyParty).filter_by(company="cacao", party_id=supplier.id)).scalar_one_or_none()
        is None
    ):
        database.session.add(CompanyParty(company="cacao", party_id=supplier.id, is_active=True))
    unit = database.session.execute(select(UOM).filter_by(code="UND")).scalar_one()

    order = PurchaseOrder(
        company="cacao",
        supplier_id=supplier.id,
        supplier_name=supplier.name,
        posting_date=FECHA_OC,
        docstatus=1,
        document_no=f"PO-LC007-{sufijo}",
        transaction_currency="USD",
        base_currency="NIO",
        exchange_rate=Decimal("36.50"),
    )
    database.session.add(order)
    database.session.flush()
    order_item = PurchaseOrderItem(
        purchase_order_id=order.id,
        item_code="ART01",
        item_name="Articulo Comercial",
        qty=Decimal("10"),
        qty_in_base_uom=Decimal("10"),
        uom=unit.code,
        rate=Decimal("1000"),
        amount=Decimal("10000"),
        base_rate=Decimal("36.50"),
        base_amount=Decimal("365000"),
    )
    database.session.add(order_item)
    database.session.flush()

    landed = ImportLandedCost(
        company="cacao",
        supplier_id=supplier.id,
        supplier_name=supplier.name,
        purchase_order_id=order.id,
        posting_date=post_date,
        document_date=post_date,
        docstatus=0,
        allocation_method="by_value",
        transaction_currency="USD",
        base_currency="NIO",
        exchange_rate=Decimal("36.90"),
    )
    database.session.add(landed)
    database.session.flush()
    landed_item = ImportLandedCostItem(
        import_landed_cost_id=landed.id,
        item_code="ART01",
        item_name="Articulo Comercial",
        qty=Decimal("10"),
        uom=unit.code,
        rate=Decimal("1000"),
        amount=Decimal("10000"),
        base_amount=Decimal("369000"),
        warehouse="BOD01",
    )
    database.session.add(landed_item)
    database.session.flush()
    database.session.add(
        DocumentRelation(
            source_type="purchase_order",
            source_id=order.id,
            source_item_id=order_item.id,
            target_type="import_landed_cost",
            target_id=landed.id,
            target_item_id=landed_item.id,
            company="cacao",
            qty=Decimal("10"),
            qty_in_base_uom=Decimal("10"),
            uom=unit.code,
            rate=Decimal("1000"),
            amount=Decimal("10000"),
            relation_type="shipment",
            status="active",
        )
    )
    database.session.commit()
    return supplier, order, order_item, landed, landed_item


def _charge_form(sufijo: str, supplier, *, idx: int = 0, **extra: str) -> dict[str, str]:
    """Datos de formulario de una fila de cargo capitalizable, con prefijo de grilla."""
    fields = {
        "concept": "Flete marítimo EUR",
        "currency": "EUR",
        "amount": "500",
        "charge_type": "charge",
        "accounting_treatment": "capitalizable_inventory_cost",
        "supplier_id": str(supplier.id),
        "support_reference": f"BL-{sufijo}",
        **extra,
    }
    return {f"charge_{key}_{idx}": value for key, value in fields.items()}


def _charges_of(landed_id: str) -> list[ImportLandedCostCharge]:
    """Devuelve los cargos persistidos de un expediente."""
    return list(
        database.session.execute(select(ImportLandedCostCharge).filter_by(import_landed_cost_id=landed_id)).scalars().all()
    )


def test_cargo_eur_en_expediente_usd_resuelve_tasa_por_fecha(entorno_contable_aislado_o_postgresql):
    """EUR 500 se valora con EUR→NIO del ILC y la cabecera convierte a USD sin rotular EUR como USD."""
    app = entorno_contable_aislado_o_postgresql.app
    del entorno_contable_aislado_o_postgresql
    with app.app_context():
        _sembrar_cuentas_y_servicio("A1")
        supplier, _order, _order_item, landed, _landed_item = _orden_y_expediente("A1")

        with app.test_request_context("/", method="POST", data=_charge_form("A1", supplier)):
            _save_import_landed_cost_charges(landed)
        landed.total_charges_amount = _landed_cost_charge_total(landed)
        landed.total_inventory_value = Decimal("10000") + _capitalizable_landed_cost_charge_total(landed)
        landed.grand_total = Decimal("10000") + landed.total_charges_amount
        landed.total_base_amount = Decimal("10000") * Decimal("36.90")
        database.session.commit()

        charge = _charges_of(landed.id)[0]
        assert charge.currency == "EUR"
        assert charge.amount == Decimal("500.00")
        assert charge.exchange_rate == Decimal("40.500000000")
        assert charge.exchange_rate_pair == "EUR/NIO"
        assert charge.exchange_rate_date == FECHA_ILC
        assert charge.exchange_rate_source == "lookup"
        assert charge.base_amount == Decimal("20250.00")
        assert landed.exchange_rate == Decimal("36.900000000")
        assert landed.total_base_amount == Decimal("369000.00")
        assert landed.total_charges_amount == Decimal("548.78")
        assert landed.total_inventory_value == Decimal("10548.78")
        assert landed.grand_total == Decimal("10548.78")

        client = app.test_client()
        login = client.post("/login", data={"usuario": "admin", "acceso": "AdminPass!123"}, follow_redirects=True)
        assert login.status_code == 200
        html = client.get(f"/buying/import-landed-cost/{landed.id}").get_data(as_text=True)
        assert "EUR 500.00" in html
        assert "NIO 20,250.00" in html
        assert "EUR/NIO" in html
        assert "USD 500.00" not in html


def test_varios_cargos_en_monedas_distintas_se_convierten_a_base_comun(entorno_contable_aislado_o_postgresql):
    """Cargos EUR y USD en un mismo expediente conservan su moneda y se suman convertidos."""
    app = entorno_contable_aislado_o_postgresql.app
    del entorno_contable_aislado_o_postgresql
    with app.app_context():
        _sembrar_cuentas_y_servicio("A2")
        supplier, _order, _order_item, landed, _landed_item = _orden_y_expediente("A2")
        datos = {
            **_charge_form("A2", supplier, idx=0, concept="Flete EUR", amount="500"),
            **_charge_form(
                "A2", supplier, idx=1, concept="Seguro USD", currency="USD", amount="100", support_reference="POL-A2"
            ),
            **_charge_form(
                "A2",
                supplier,
                idx=2,
                concept="Aduana EUR manual",
                amount="200",
                exchange_rate="41",
                support_reference="ADU-A2",
            ),
        }
        with app.test_request_context("/", method="POST", data=datos):
            _save_import_landed_cost_charges(landed)
        landed.total_charges_amount = _landed_cost_charge_total(landed)
        landed.grand_total = Decimal("10000") + landed.total_charges_amount
        database.session.commit()

        charges = {charge.concept: charge for charge in _charges_of(landed.id)}
        assert charges["Flete EUR"].currency == "EUR"
        assert charges["Flete EUR"].exchange_rate == Decimal("40.500000000")
        assert charges["Flete EUR"].exchange_rate_source == "lookup"
        assert charges["Seguro USD"].currency == "USD"
        assert charges["Seguro USD"].exchange_rate == Decimal("36.900000000")
        assert charges["Seguro USD"].exchange_rate_source == "lookup"
        assert charges["Seguro USD"].exchange_rate_pair == "USD/NIO"
        assert charges["Aduana EUR manual"].currency == "EUR"
        assert charges["Aduana EUR manual"].exchange_rate == Decimal("41.000000000")
        assert charges["Aduana EUR manual"].exchange_rate_source == "manual"
        assert charges["Aduana EUR manual"].base_amount == Decimal("8200.00")
        assert sum((Decimal(str(c.base_amount)) for c in charges.values()), Decimal("0")) == Decimal("32140.00")
        assert landed.total_charges_amount == Decimal("871.00")
        assert landed.grand_total == Decimal("10871.00")


def test_ausencia_de_tasa_bloquea_el_cargo_sin_efectos(entorno_contable_aislado_o_postgresql):
    """Sin tasa aplicable a la fecha del ILC se rechaza la carga sin crear evidencia."""
    app = entorno_contable_aislado_o_postgresql.app
    del entorno_contable_aislado_o_postgresql
    with app.app_context():
        _sembrar_cuentas_y_servicio("A3")
        supplier, _order, _order_item, landed, _landed_item = _orden_y_expediente("A3", post_date=date(2026, 5, 11))
        datos = _charge_form("A3", supplier, idx=0)
        with app.test_request_context("/", method="POST", data=datos):
            with pytest.raises(ValueError, match="No existe tipo de cambio"):
                _save_import_landed_cost_charges(landed)

        assert _charges_of(landed.id) == []
        assert landed.total_charges_amount is None
        assert database.session.execute(select(GLEntry)).scalars().all() == []


def test_cargo_legacy_sin_moneda_usa_la_del_expediente(entorno_contable_aislado_o_postgresql):
    """Un cargo previo sin columna de moneda conserva la interpretación histórica."""
    entorno = entorno_contable_aislado_o_postgresql
    with entorno.app.app_context():
        landed = ImportLandedCost(
            company="cacao",
            posting_date=FECHA_ILC,
            docstatus=0,
            allocation_method="by_value",
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(landed)
        database.session.flush()
        charge = ImportLandedCostCharge(
            import_landed_cost_id=landed.id,
            concept="Flete histórico",
            charge_type="charge",
            amount=Decimal("20"),
            base_amount=Decimal("20"),
            exchange_rate=Decimal("1"),
            accounting_treatment="capitalizable_inventory_cost",
        )
        database.session.add(charge)
        database.session.commit()

        assert charge.currency is None
        assert effective_charge_currency(charge, landed) == "NIO"
        assert _landed_cost_charge_in_document_currency(charge, landed) == Decimal("20.00")
        assert _capitalizable_landed_cost_charge_total(landed) == Decimal("20.00")
        assert _landed_cost_charge_total(landed) == Decimal("20.00")
        assert _charge_amount_at_rate(charge, Decimal("1")) == Decimal("20")
        assert compare_landed_cost_amounts([], [charge], [], "NIO", confirmed=True)[0]["currency"] == "NIO"


def test_prorrateo_valoracion_y_puente_con_cargo_eur(entorno_contable_aislado_o_postgresql):
    """El cargo EUR capitalizado por su tasa propia llega al inventario y a la cuenta puente."""
    entorno = entorno_contable_aislado_o_postgresql
    with entorno.app.app_context():
        _sembrar_cuentas_y_servicio("A4")
        supplier, _order, _order_item, landed, landed_item = _orden_y_expediente("A4")
        with entorno.app.test_request_context("/", method="POST", data=_charge_form("A4", supplier)):
            _save_import_landed_cost_charges(landed)
        landed.total_charges_amount = _landed_cost_charge_total(landed)
        landed.total_inventory_value = Decimal("10000") + _capitalizable_landed_cost_charge_total(landed)
        landed.grand_total = Decimal("10000") + landed.total_charges_amount
        landed.docstatus = 1
        database.session.commit()

        receipt = PurchaseReceipt(
            company="cacao",
            supplier_id=supplier.id,
            supplier_name=supplier.name,
            purchase_order_id=landed.purchase_order_id,
            import_landed_cost_id=landed.id,
            posting_date=FECHA_RECEPCION,
            docstatus=1,
            transaction_currency="USD",
            base_currency="NIO",
            exchange_rate=Decimal("36.90"),
            is_return=False,
        )
        database.session.add(receipt)
        database.session.flush()
        receipt_item = PurchaseReceiptItem(
            purchase_receipt_id=receipt.id,
            item_code="ART01",
            item_name="Articulo Comercial",
            qty=Decimal("10"),
            qty_in_base_uom=Decimal("10"),
            uom="UND",
            rate=Decimal("1000"),
            amount=Decimal("10000"),
            warehouse="BOD01",
        )
        database.session.add(receipt_item)
        database.session.flush()
        database.session.add(
            DocumentRelation(
                source_type="import_landed_cost",
                source_id=landed.id,
                source_item_id=landed_item.id,
                target_type="purchase_receipt",
                target_id=receipt.id,
                target_item_id=receipt_item.id,
                company="cacao",
                qty=Decimal("10"),
                qty_in_base_uom=Decimal("10"),
                uom="UND",
                rate=Decimal("1000"),
                amount=Decimal("10000"),
                relation_type="receipt",
                status="active",
            )
        )
        actor = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        with audit_actor(actor.id, actor.name), approved_execution(receipt, actor.id):
            post_purchase_receipt(receipt)
        database.session.commit()

        allocation = database.session.execute(
            select(LandedCostAllocation).filter_by(document_type="purchase_receipt", document_id=receipt.id)
        ).scalar_one()
        assert allocation.allocated_amount == Decimal("548.78")
        assert abs(Decimal(str(allocation.allocated_amount)) * Decimal("36.90") - Decimal("20250.00")) <= Decimal("0.05")

        layer = database.session.execute(
            select(StockValuationLayer).filter_by(voucher_type="purchase_receipt", voucher_id=receipt.id)
        ).scalar_one()
        assert abs(Decimal(str(layer.stock_value_difference)) - Decimal("389250.00")) <= Decimal("0.05")
        bin_row = database.session.execute(
            select(StockBin).filter_by(company="cacao", item_code="ART01", warehouse="BOD01")
        ).scalar_one()
        assert abs(Decimal(str(bin_row.stock_value)) - Decimal("389250.00")) <= Decimal("0.05")

        defaults = database.session.execute(select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
        primary_book = database.session.execute(select(Book).filter_by(entity="cacao", is_primary=True)).scalar_one()
        bridge_credit = database.session.execute(
            select(func.coalesce(func.sum(GLEntry.credit), 0)).where(
                GLEntry.voucher_id == receipt.id,
                GLEntry.ledger_id == primary_book.id,
                GLEntry.account_id == defaults.landed_cost_pending_account_id,
            )
        ).scalar_one()
        assert abs(Decimal(str(bridge_credit)) - Decimal("20250.00")) <= Decimal("0.05")


def test_factura_cargo_eur_se_emite_en_eur_y_no_acepta_otra_moneda(entorno_contable_aislado_o_postgresql):
    """La factura del cargo EUR usa EUR y genera CxP en EUR; USD se rechaza."""
    entorno = entorno_contable_aislado_o_postgresql
    with entorno.app.app_context():
        service, _pending, _inventory, _warehouse = _sembrar_cuentas_y_servicio("A5")
        supplier, _order, _order_item, landed, _landed_item = _orden_y_expediente("A5")
        with entorno.app.test_request_context("/", method="POST", data=_charge_form("A5", supplier)):
            _save_import_landed_cost_charges(landed)
        landed.total_charges_amount = _landed_cost_charge_total(landed)
        landed.grand_total = Decimal("10000") + landed.total_charges_amount
        landed.docstatus = 1
        database.session.commit()
        charge = _charges_of(landed.id)[0]

        client = entorno.app.test_client()
        login = client.post("/login", data={"usuario": "admin", "acceso": "AdminPass!123"}, follow_redirects=True)
        assert login.status_code == 200

        form_page = client.get(f"/buying/import-landed-cost/{landed.id}/invoice?supplier_id={supplier.id}")
        assert form_page.status_code == 200
        assert 'name="transaction_currency" value="EUR"' in form_page.get_data(as_text=True)

        base_data = {
            "supplier_id": str(supplier.id),
            "supplier_invoice_no": f"FLETE-EUR-{landed.id}",
            "posting_date": FECHA_RECEPCION.isoformat(),
            "transaction_currency": "USD",
            "include_charge": str(charge.id),
            f"item_code_{charge.id}": service.code,
            f"amount_{charge.id}": "500",
        }
        rejected = client.post(f"/buying/import-landed-cost/{landed.id}/invoice", data=base_data)
        assert rejected.status_code == 200
        assert (
            database.session.execute(
                select(PurchaseInvoice).filter_by(supplier_invoice_no=base_data["supplier_invoice_no"])
            ).scalar_one_or_none()
            is None
        )

        accepted = client.post(
            f"/buying/import-landed-cost/{landed.id}/invoice",
            data={**base_data, "transaction_currency": "EUR", "supplier_invoice_no": "FLETE-EUR-OK"},
        )
        assert accepted.status_code == 302
        invoice = database.session.execute(select(PurchaseInvoice).filter_by(supplier_invoice_no="FLETE-EUR-OK")).scalar_one()
        assert invoice.transaction_currency == "EUR"
        assert invoice.exchange_rate == Decimal("40.500000000")
        assert invoice.grand_total == Decimal("500.00")
        assert invoice.base_grand_total == Decimal("20250.00")
        invoice_item = database.session.execute(
            select(PurchaseInvoiceItem).filter_by(import_landed_cost_charge_id=charge.id)
        ).scalar_one()
        assert invoice_item.amount == Decimal("500.00")
        assert invoice_item.base_amount == Decimal("20250.00")


def test_edicion_borrador_conserva_tasa_lookup_si_no_se_sobrescribe(entorno_contable_aislado_o_postgresql):
    """Editar un borrador sin tasa manual mantiene la fuente lookup y su conversión."""
    entorno = entorno_contable_aislado_o_postgresql
    with entorno.app.app_context():
        _sembrar_cuentas_y_servicio("A6")
        supplier, order, order_item, landed, landed_item = _orden_y_expediente("A6")
        with entorno.app.test_request_context("/", method="POST", data=_charge_form("A6", supplier)):
            _save_import_landed_cost_charges(landed)
        landed.total_charges_amount = _landed_cost_charge_total(landed)
        landed.total_inventory_value = Decimal("10000") + _capitalizable_landed_cost_charge_total(landed)
        landed.grand_total = Decimal("10000") + landed.total_charges_amount
        landed_id = str(landed.id)
        database.session.commit()

        client = entorno.app.test_client()
        login = client.post("/login", data={"usuario": "admin", "acceso": "AdminPass!123"}, follow_redirects=True)
        assert login.status_code == 200
        page = client.get(f"/buying/import-landed-cost/{landed_id}/edit")
        assert page.status_code == 200
        html = page.get_data(as_text=True)
        assert 'name="charge_exchange_rate_0" step="0.000000001" min="0" value=""' in html

        response = client.post(
            f"/buying/import-landed-cost/{landed_id}/edit",
            data={
                "version": str(landed.version),
                "company": "cacao",
                "posting_date": FECHA_ILC.isoformat(),
                "allocation_method": "by_value",
                "remarks": "Edición sin tocar la tasa del catálogo",
                "item_item_code_0": landed_item.item_code,
                "item_item_name_0": landed_item.item_name or landed_item.item_code,
                "item_qty_0": str(landed_item.qty),
                "item_uom_0": landed_item.uom or "UND",
                "item_rate_0": str(landed_item.rate),
                "item_amount_0": str(landed_item.amount),
                "item_source_type_0": "purchase_order",
                "item_source_id_0": str(order.id),
                "item_source_item_id_0": str(order_item.id),
                "charge_concept_0": "Flete marítimo EUR",
                "charge_currency_0": "EUR",
                "charge_amount_0": "500",
                "charge_exchange_rate_0": "",
                "charge_charge_type_0": "charge",
                "charge_supplier_id_0": str(supplier.id),
                "charge_support_reference_0": "BL-A6",
                "charge_accounting_treatment_0": "capitalizable_inventory_cost",
                "charge_account_id_0": "",
                "charge_allocation_method_0": "",
                "charge_target_item_id_0": "",
            },
        )
        assert response.status_code == 302
        charge = database.session.execute(
            select(ImportLandedCostCharge).filter_by(import_landed_cost_id=landed_id)
        ).scalar_one()
        assert charge.currency == "EUR"
        assert charge.exchange_rate == Decimal("40.500000000")
        assert charge.exchange_rate_source == "lookup"
        assert charge.exchange_rate_pair == "EUR/NIO"
        assert charge.exchange_rate_date == FECHA_ILC
        assert charge.base_amount == Decimal("20250.00")
