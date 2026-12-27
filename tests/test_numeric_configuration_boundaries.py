# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1746/#2108: valida números de configuración antes de persistirlos."""

import os
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import select

from cacao_accounting.database import ApprovalMatrix, Item, SalesMatchingConfig, User, database
from cacao_accounting.inventario.service import (
    InventoryServiceError,
    ItemParams,
    create_item_with_uoms,
    update_item_with_uoms,
)
from cacao_accounting.matching_config_service import update_matching_config

DESKTOP = os.environ.get("CACAO_ACCOUNTING_DESKTOP", "").strip().lower() in {"1", "true", "yes", "on"}


@pytest.mark.skipif(DESKTOP, reason="La matriz de aprobación no aplica en modo escritorio.")
@pytest.mark.parametrize(
    "case",
    [
        ("500", "100", "1", "mayor o igual"),
        ("-1", "", "1", "no puede ser negativo"),
        ("0", "-1", "1", "no puede ser negativo"),
        ("Infinity", "", "1", "número finito"),
        ("abc", "", "1", "número válido"),
        ("0", "", "0", "nivel de aprobación"),
        ("0", "", "no-int", "nivel de aprobación"),
    ],
)
@pytest.mark.usefixtures("entorno_contable")
def test_approval_rule_rejects_invalid_ranges_and_levels(app, authenticated_client, case):
    """La ruta rechaza valores inválidos y no persiste reglas."""
    min_amount, max_amount, approval_level, message = case
    with app.app_context():
        original_rule_ids = {row.id for row in database.session.execute(select(ApprovalMatrix)).scalars()}
        user = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        user_id = user.id

    response = authenticated_client("admin").post(
        "/settings/approval-matrix",
        data={
            "action": "add_rule",
            "company": "cacao",
            "user_id": user_id,
            "document_type": "sales_invoice",
            "min_amount": min_amount,
            "max_amount": max_amount,
            "approval_level": approval_level,
        },
        follow_redirects=True,
    )

    assert response.status_code == 200
    assert message in response.get_data(as_text=True)

    with app.app_context():
        current_rule_ids = {row.id for row in database.session.execute(select(ApprovalMatrix)).scalars()}
        assert current_rule_ids == original_rule_ids


@pytest.mark.skipif(DESKTOP, reason="La matriz de aprobación no aplica en modo escritorio.")
@pytest.mark.usefixtures("entorno_contable")
def test_approval_rule_accepts_finite_ordered_range(app, authenticated_client):
    """La ruta persiste los límites decimales válidos sin alterar su valor."""
    with app.app_context():
        user = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        user_id = user.id

    response = authenticated_client("admin").post(
        "/settings/approval-matrix",
        data={
            "action": "add_rule",
            "company": "cacao",
            "user_id": user_id,
            "document_type": "sales_invoice",
            "min_amount": "0.1250",
            "max_amount": "100.2500",
            "approval_level": "1",
        },
        follow_redirects=True,
    )

    assert response.status_code == 200
    assert "Regla de aprobación creada correctamente." in response.get_data(as_text=True)
    with app.app_context():
        rule = database.session.execute(
            select(ApprovalMatrix).filter_by(company_id="cacao", user_id=user_id, document_type="sales_invoice")
        ).scalar_one()
        assert rule.min_amount == Decimal("0.1250")
        assert rule.max_amount == Decimal("100.2500")
        assert rule.approval_level == 1


@pytest.mark.usefixtures("entorno_contable")
def test_sales_matching_rejects_negative_price_tolerance_without_mutation(app):
    """La tolerancia negativa no se guarda ni se convierte en revisión pendiente."""
    previous_desktop = app.config.get("MODO_ESCRITORIO")
    app.config["MODO_ESCRITORIO"] = True
    try:
        with app.app_context():
            transaction = database.session.begin_nested()
            try:
                config = database.session.execute(select(SalesMatchingConfig).filter_by(company="cacao")).scalar_one_or_none()
                if config is None:
                    config = SalesMatchingConfig(
                        company="cacao",
                        matching_type="3-way",
                        price_tolerance_type="percentage",
                        price_tolerance_value=Decimal("0"),
                        require_sales_order=True,
                        allow_price_difference=False,
                    )
                    database.session.add(config)
                    database.session.flush()
                original_tolerance = config.price_tolerance_value

                with pytest.raises(ValueError, match="no puede ser negativo"):
                    update_matching_config(
                        "sales",
                        "cacao",
                        {
                            "matching_type": "3-way",
                            "price_tolerance_type": "percentage",
                            "price_tolerance_value": "-1",
                            "require_sales_order": True,
                            "allow_price_difference": False,
                        },
                    )

                database.session.refresh(config)
                assert config.price_tolerance_value == original_tolerance
            finally:
                transaction.rollback()
    finally:
        app.config["MODO_ESCRITORIO"] = previous_desktop


@pytest.mark.parametrize("rate", [Decimal("-1"), Decimal("-0.01")])
@pytest.mark.usefixtures("entorno_contable")
@pytest.mark.usefixtures("master_actor")
def test_item_service_rejects_negative_standard_rate_without_mutating_item(app, rate):
    """El writer de artículos no guarda una tarifa que luego viola el contrato de ventas."""
    with app.app_context():
        item = database.session.execute(select(Item).filter_by(code="ART01")).scalar_one()
        original_rate = item.standard_rate
        params = ItemParams(name=item.name, default_uom=item.default_uom, standard_rate=rate)

        with pytest.raises(InventoryServiceError, match="no puede ser negativo"):
            update_item_with_uoms(item.code, params)

        database.session.refresh(item)
        assert item.standard_rate == original_rate


@pytest.mark.usefixtures("entorno_contable")
@pytest.mark.usefixtures("master_actor")
def test_item_update_accepts_zero_standard_rate(app):
    """El límite permitido es no negativo; una tarifa gratuita sigue siendo válida."""
    with app.app_context():
        transaction = database.session.begin_nested()
        item = database.session.execute(select(Item).filter_by(code="ART01")).scalar_one()
        updated = update_item_with_uoms(
            item.code,
            ItemParams(
                name=item.name,
                item_type=item.item_type,
                is_stock_item=item.is_stock_item,
                is_purchase_item=item.is_purchase_item,
                is_sale_item=item.is_sale_item,
                default_uom=item.default_uom,
                standard_rate=Decimal("0"),
            ),
        )
        assert updated.standard_rate == Decimal("0")
        transaction.rollback()


@pytest.mark.usefixtures("entorno_contable")
@pytest.mark.usefixtures("master_actor")
def test_item_create_rejects_negative_standard_rate_before_persisting(app):
    """El writer de alta valida la tarifa antes de insertar el artículo."""
    with app.app_context():
        code = "NEG" + uuid4().hex[:8].upper()
        params = ItemParams(name="Artículo inválido", standard_rate=Decimal("-0.01"))

        with pytest.raises(InventoryServiceError, match="no puede ser negativo"):
            create_item_with_uoms(params, code=code)

        assert database.session.execute(select(Item).filter_by(code=code)).scalar_one_or_none() is None
