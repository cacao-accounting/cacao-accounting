# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2386: aprobar la cancelación de un landed cost ejecuta la anulación real.

La regresión anterior monkeypatcheaba el dispatcher. Esta prueba usa el flujo
de aprobación real: solicitud con `ApprovalEngine.request_cancellation()`,
aprobación con `ApprovalEngine.approve()` y verificación de GL/SVL/relaciones.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

from cacao_accounting.approval_engine import PENDING_CANCELLATION_STATUS, ApprovalEngine
from cacao_accounting.database import (
    Accounts,
    ApprovalMatrix,
    Book,
    CacaoConfig,
    DocumentRelation,
    GLEntry,
    ImportLandedCost,
    Item,
    LandedCostAllocation,
    Modules,
    Party,
    PurchaseInvoice,
    StockBin,
    StockLedgerEntry,
    StockValuationLayer,
    User,
    UserCompanyAccess,
    Warehouse,
    WarehouseCompanyAccount,
    database,
)

FECHA = date(2026, 5, 20)


def _seed_landed_cost(app) -> dict[str, str]:
    """Crea un landed cost aprobado con GL, capa de valor y relación de origen."""
    with app.app_context():
        sufijo = uuid4().hex[:6]
        item = database.session.execute(database.select(Item).filter_by(code="ART01")).scalar_one()
        bodega = database.session.execute(database.select(Warehouse).limit(1)).scalar_one()
        inventario = Accounts(
            entity="cacao",
            code=f"LCI{sufijo}",
            name="Inventario landed cost",
            classification="asset",
            account_type="stock",
        )
        puente = Accounts(
            entity="cacao",
            code=f"LCP{sufijo}",
            name="Puente landed cost",
            classification="liability",
        )
        database.session.add_all([inventario, puente])
        database.session.flush()
        libro = database.session.execute(database.select(Book).filter_by(entity="cacao", is_primary=True)).scalar_one()
        proveedor = database.session.execute(database.select(Party).filter_by(code="PRV001")).scalar_one()
        factura = PurchaseInvoice(
            company="cacao",
            posting_date=FECHA,
            docstatus=1,
            document_type="purchase_invoice",
            document_no=f"PI-LC-{sufijo}",
            supplier_id=proveedor.id,
            supplier_name=proveedor.name,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(factura)
        database.session.flush()
        if (
            database.session.execute(
                database.select(WarehouseCompanyAccount).filter_by(warehouse_code=bodega.code)
            ).scalar_one_or_none()
            is None
        ):
            database.session.add(
                WarehouseCompanyAccount(
                    warehouse_code=bodega.code,
                    company="cacao",
                    inventory_account_id=inventario.id,
                    is_active=True,
                )
            )
        documento = ImportLandedCost(
            company="cacao",
            posting_date=FECHA,
            document_date=FECHA,
            document_type="import_landed_cost",
            allocation_method="by_value",
            purchase_invoice_id=factura.id,
            supplier_id=proveedor.id,
            supplier_name=proveedor.name,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            docstatus=1,
            document_no=f"LC-{sufijo}",
        )
        database.session.add(documento)
        database.session.flush()
        originales = [
            GLEntry(
                company="cacao",
                ledger_id=libro.id,
                account_id=inventario.id,
                account_code=inventario.code,
                voucher_type="import_landed_cost",
                voucher_id=str(documento.id),
                posting_date=FECHA,
                debit=Decimal("10"),
                credit=Decimal("0"),
                debit_in_account_currency=Decimal("10"),
                credit_in_account_currency=Decimal("0"),
                account_currency="NIO",
                company_currency="NIO",
                exchange_rate=Decimal("1"),
                is_cancelled=False,
            ),
            GLEntry(
                company="cacao",
                ledger_id=libro.id,
                account_id=puente.id,
                account_code=puente.code,
                voucher_type="import_landed_cost",
                voucher_id=str(documento.id),
                posting_date=FECHA,
                debit=Decimal("0"),
                credit=Decimal("10"),
                debit_in_account_currency=Decimal("0"),
                credit_in_account_currency=Decimal("10"),
                account_currency="NIO",
                company_currency="NIO",
                exchange_rate=Decimal("1"),
                is_cancelled=False,
            ),
        ]
        database.session.add_all(originales)
        database.session.add(
            StockBin(
                company="cacao",
                item_code=item.code,
                warehouse=bodega.code,
                actual_qty=Decimal("10"),
                stock_value=Decimal("110"),
                valuation_rate=Decimal("11"),
            )
        )
        database.session.flush()
        capa = StockValuationLayer(
            item_code=item.code,
            warehouse=bodega.code,
            company="cacao",
            qty=Decimal("0"),
            rate=Decimal("11"),
            stock_value_difference=Decimal("10"),
            remaining_qty=Decimal("10"),
            remaining_stock_value=Decimal("110"),
            voucher_type="import_landed_cost",
            voucher_id=str(documento.id),
            posting_date=FECHA,
        )
        database.session.add(capa)
        database.session.flush()
        database.session.add(
            LandedCostAllocation(
                company="cacao",
                document_type="import_landed_cost",
                document_id=str(documento.id),
                document_line_id=f"line-{sufijo}",
                item_code=item.code,
                warehouse=bodega.code,
                posting_date=FECHA,
                base_amount=Decimal("10"),
                allocated_amount=Decimal("10"),
                final_inventory_cost=Decimal("10"),
                unit_inventory_cost=Decimal("1"),
                stock_valuation_layer_id=capa.id,
            )
        )
        database.session.add(
            DocumentRelation(
                source_type="purchase_invoice",
                source_id=str(factura.id),
                target_type="import_landed_cost",
                target_id=str(documento.id),
                company="cacao",
                amount=Decimal("10"),
                qty=Decimal("1"),
                relation_type="landed_cost_allocation",
                status="active",
            )
        )
        database.session.commit()
        return {
            "documento": str(documento.id),
            "capa": str(capa.id),
            "originales": [str(entry.id) for entry in originales],
            "factura": str(factura.id),
            "item": item.code,
            "bodega": bodega.code,
        }


def _approval_users(app) -> tuple[str, str]:
    """Crea solicitante y aprobador con acceso a la compañía y configura el motor."""
    with app.app_context():
        if database.session.execute(database.select(Modules).filter_by(module="purchases")).scalar_one_or_none() is None:
            database.session.add(Modules(module="purchases", default=False, enabled=True))
        solicitante = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        aprobador = User(
            id=f"aprobador-{uuid4().hex[:6]}",
            user=f"aprobador-{uuid4().hex[:6]}",
            name="Aprobador landed cost",
            password=b"x",
            classification="admin",
            active=True,
            company="cacao",
        )
        database.session.add(aprobador)
        database.session.flush()
        for user_id in (solicitante.id, aprobador.id):
            exists = database.session.execute(
                database.select(UserCompanyAccess.id).filter_by(user_id=user_id, company_code="cacao")
            ).scalar_one_or_none()
            if exists is None:
                database.session.add(UserCompanyAccess(user_id=user_id, company_code="cacao"))
        database.session.add_all(
            [
                CacaoConfig(key="approval_engine_enabled_cacao", value="1"),
                ApprovalMatrix(
                    company_id="cacao",
                    document_type="import_landed_cost",
                    user_id=aprobador.id,
                    min_amount=Decimal("0"),
                    approval_level=1,
                    enabled=True,
                ),
            ]
        )
        database.session.commit()
        return solicitante.id, aprobador.id


def _assert_gl_append_only_reversal(ids: dict[str, str]) -> None:
    """Each posted GL line remains intact and receives one exact reversal."""
    originals = database.session.execute(database.select(GLEntry).where(GLEntry.id.in_(ids["originales"]))).scalars().all()
    assert len(originals) == 2
    assert all(entry.is_cancelled for entry in originals)
    originals_by_id = {str(entry.id): entry for entry in originals}
    reversals = (
        database.session.execute(
            database.select(GLEntry).where(
                GLEntry.voucher_type == "import_landed_cost",
                GLEntry.voucher_id == ids["documento"],
                GLEntry.is_reversal.is_(True),
            )
        )
        .scalars()
        .all()
    )
    reversals_by_source = {str(entry.reversal_of): entry for entry in reversals}
    assert set(reversals_by_source) == set(ids["originales"])
    assert all(not entry.is_cancelled for entry in reversals)
    for original_id, original in originals_by_id.items():
        reversal = reversals_by_source[original_id]
        assert (reversal.account_id, reversal.ledger_id) == (original.account_id, original.ledger_id)
        assert (reversal.debit, reversal.credit) == (original.credit, original.debit)
        assert reversal.posting_date == FECHA
        assert (original.debit, original.credit) in {
            (Decimal("10"), Decimal("0")),
            (Decimal("0"), Decimal("10")),
        }


def _assert_inventory_value_reversal(ids: dict[str, str]) -> None:
    """Landed cost cancellation restores stock value without erasing layers."""
    original_layer = database.session.get(StockValuationLayer, ids["capa"])
    assert original_layer is not None
    assert (
        original_layer.stock_value_difference,
        original_layer.remaining_qty,
        original_layer.remaining_stock_value,
    ) == (Decimal("10"), Decimal("10"), Decimal("110"))
    layers = (
        database.session.execute(
            database.select(StockValuationLayer).where(
                StockValuationLayer.voucher_type == "import_landed_cost",
                StockValuationLayer.voucher_id == ids["documento"],
            )
        )
        .scalars()
        .all()
    )
    assert original_layer in layers
    assert any(
        (layer.stock_value_difference, layer.remaining_qty, layer.remaining_stock_value)
        == (Decimal("-10"), Decimal("10"), Decimal("100"))
        for layer in layers
    )
    stock_bin = database.session.execute(
        database.select(StockBin).filter_by(company="cacao", item_code=ids["item"], warehouse=ids["bodega"])
    ).scalar_one()
    assert (stock_bin.actual_qty, stock_bin.stock_value, stock_bin.valuation_rate) == (
        Decimal("10"),
        Decimal("100"),
        Decimal("10"),
    )
    stock_reversals = (
        database.session.execute(
            database.select(StockLedgerEntry).where(
                StockLedgerEntry.voucher_type == "import_landed_cost",
                StockLedgerEntry.voucher_id == ids["documento"],
                StockLedgerEntry.stock_value_difference == Decimal("-10"),
            )
        )
        .scalars()
        .all()
    )
    assert len(stock_reversals) == 1
    stock_reversal = stock_reversals[0]
    assert (
        stock_reversal.qty_change,
        stock_reversal.qty_after_transaction,
        stock_reversal.stock_value_difference,
        stock_reversal.stock_value,
    ) == (Decimal("0"), Decimal("10"), Decimal("-10"), Decimal("100"))


def _assert_reverted_allocation_evidence(ids: dict[str, str]) -> None:
    """The source relation is marked reverted and allocation evidence survives."""
    relation = database.session.execute(
        database.select(DocumentRelation).filter_by(target_type="import_landed_cost", target_id=ids["documento"])
    ).scalar_one()
    assert (relation.source_type, relation.source_id) == ("purchase_invoice", ids["factura"])
    assert relation.status == "reverted"
    assert relation.reversed_at is not None
    invoice = database.session.get(PurchaseInvoice, ids["factura"])
    assert invoice is not None and invoice.docstatus == 1
    allocations = (
        database.session.execute(database.select(LandedCostAllocation).filter_by(document_id=ids["documento"])).scalars().all()
    )
    assert len(allocations) == 1
    assert allocations[0].stock_valuation_layer_id == ids["capa"]
    assert allocations[0].allocated_amount == Decimal("10")


def test_aprobar_cancelacion_ejecuta_anulacion_append_only(entorno_contable_aislado, monkeypatch):
    """La aprobación real deja docstatus=2, reversos y evidencia original intacta."""
    application = entorno_contable_aislado.app
    monkeypatch.setitem(application.config, "MODO_ESCRITORIO", False)
    ids = _seed_landed_cost(application)
    solicitante_id, aprobador_id = _approval_users(application)

    with application.app_context():
        documento = database.session.get(ImportLandedCost, ids["documento"])
        solicitante = database.session.get(User, solicitante_id)
        aprobador = database.session.get(User, aprobador_id)
        solicitud = ApprovalEngine.request_cancellation(
            documento,
            reason="Anulación aprobada de landed cost",
            cancellation_date=FECHA,
            actor=solicitante,
        )
        assert solicitud is not None
        assert solicitud.status == PENDING_CANCELLATION_STATUS
        database.session.commit()

        assert ApprovalEngine.approve(documento, aprobador) is True
        database.session.commit()

        documento = database.session.get(ImportLandedCost, ids["documento"])
        assert documento is not None and documento.docstatus == 2
        solicitud = database.session.get(type(solicitud), solicitud.id)
        assert solicitud is not None and solicitud.status == "Approved"
        _assert_gl_append_only_reversal(ids)
        _assert_inventory_value_reversal(ids)
        _assert_reverted_allocation_evidence(ids)
