# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Catálogos fiscales, reglas y tarifas operables sin HTTP (#2841)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from cacao_accounting.admin import catalog_master_service as catalog
from cacao_accounting.admin import item_price_service as prices
from cacao_accounting.contabilidad.ledger_mapping_service import LedgerMappingError
from cacao_accounting.database import (
    Accounts,
    AuditTrail,
    Book,
    Item,
    ItemPrice,
    LedgerMappingRule,
    PriceList,
    Tax,
    TaxRule,
    TaxTemplate,
    TaxTemplateItem,
    UOM,
    User,
    UserCompanyAccess,
    database,
)
from cacao_accounting.internal_control_service import audit_actor


def _actor_context():
    """Asegura acceso de compañía al administrador y devuelve el contexto de actor."""
    admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
    if (
        database.session.execute(database.select(UserCompanyAccess).filter_by(user_id=admin.id, company_code="cacao")).first()
        is None
    ):
        database.session.add(UserCompanyAccess(user_id=admin.id, company_code="cacao"))
        database.session.commit()
    return audit_actor(str(admin.id), admin.name)


def _price_references() -> tuple[Item, PriceList]:
    """Crea artículo, unidad y lista activos para probar tarifas."""
    suffix = uuid4().hex[:8]
    unit = UOM(code=f"U{suffix}", name="Unidad", is_active=True)
    database.session.add(unit)
    database.session.flush()
    item = Item(
        code=f"ART{suffix}",
        name="Artículo",
        item_type="service",
        is_stock_item=False,
        is_sale_item=True,
        is_purchase_item=False,
        default_uom=unit.code,
        is_active=True,
    )
    price_list = PriceList(
        name=f"Lista {suffix}",
        company="cacao",
        currency="NIO",
        is_selling=True,
        is_active=True,
    )
    database.session.add_all([item, price_list])
    database.session.commit()
    return item, price_list


def test_tax_web_and_service_create_match_and_audit(app, authenticated_client):
    """Impuesto creado por web y servicio conserva datos y actor."""
    web_name, service_name = f"IVA web {uuid4().hex[:8]}", f"IVA servicio {uuid4().hex[:8]}"
    values = {"rate": "15", "tax_type": "percentage", "applies_to": "both", "is_active": "on"}
    response = authenticated_client("admin").post("/settings/taxes", data={**values, "name": web_name})
    assert response.status_code == 302
    with app.app_context():
        admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        with audit_actor(str(admin.id), admin.name):
            catalog.create_tax({**values, "name": service_name})
            database.session.commit()
        for name in (web_name, service_name):
            tax = database.session.execute(database.select(Tax).filter_by(name=name)).scalar_one()
            assert (tax.rate, tax.tax_type, tax.applies_to, tax.is_active) == (
                Decimal("15"),
                "percentage",
                "both",
                True,
            )
            event = database.session.execute(
                database.select(AuditTrail).filter_by(document_type="tax", document_id=tax.id, action="created")
            ).scalar_one()
            assert event.actor_user_id == admin.id


def test_tax_service_rejects_anonymous_and_invalid_values(app):
    """El servicio fiscal no depende del formulario y falla cerrado."""
    with app.app_context():
        with audit_actor(None, "sin identidad"), pytest.raises(PermissionError):
            catalog.create_tax({"name": "Anónimo", "rate": "10", "tax_type": "percentage"})
        with _actor_context():
            with pytest.raises(ValueError, match="tipo de impuesto"):
                catalog.create_tax({"name": "Mal tipo", "rate": "10", "tax_type": "otro"})
            with pytest.raises(ValueError, match="cuenta contable"):
                catalog.create_tax(
                    {"name": "Mala cuenta", "rate": "10", "tax_type": "percentage", "account_id": "inexistente"}
                )
            with pytest.raises(ValueError, match="finito"):
                catalog.create_tax({"name": "Infinito", "rate": "Infinity", "tax_type": "percentage"})
        database.session.rollback()
        assert database.session.execute(database.select(Tax).filter_by(name="Mal tipo")).first() is None


def test_tax_template_and_item_service_match_web_and_audit(app, authenticated_client):
    """Plantilla y línea fiscal comparten reglas entre ruta y servicio."""
    suffix = uuid4().hex[:8]
    response = authenticated_client("admin").post(
        "/settings/tax-templates",
        data={"name": f"Plantilla web {suffix}", "company": "cacao", "template_type": "selling", "is_active": "on"},
    )
    assert response.status_code == 302
    with app.app_context():
        admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        with audit_actor(str(admin.id), admin.name):
            template = catalog.create_tax_template(
                {"name": f"Plantilla servicio {suffix}", "company": "cacao", "template_type": "selling", "is_active": True}
            )
            tax = catalog.create_tax(
                {"name": f"IVA {suffix}", "rate": "15", "tax_type": "percentage", "applies_to": "sales", "is_active": "on"}
            )
            item = catalog.create_tax_template_item(
                template.id,
                {
                    "sequence": "5",
                    "tax_id": tax.id,
                    "calculation_base": "previous_total",
                    "behavior": "deductive",
                    "is_inclusive": "on",
                },
            )
            database.session.commit()
            item_id = item.id
        web_template = database.session.execute(
            database.select(TaxTemplate).filter_by(name=f"Plantilla web {suffix}")
        ).scalar_one()
        assert web_template.company == "cacao"
        saved_item = database.session.get(TaxTemplateItem, item_id)
        assert saved_item is not None
        assert (saved_item.sequence, saved_item.calculation_base, saved_item.behavior, saved_item.is_inclusive) == (
            5,
            "previous_total",
            "deductive",
            True,
        )
        for document_type, document_id in (("tax_template", web_template.id), ("tax_template_item", item_id)):
            event = database.session.execute(
                database.select(AuditTrail).filter_by(document_type=document_type, document_id=document_id, action="created")
            ).scalar_one()
            assert event.actor_user_id == admin.id


def test_tax_template_item_service_rejects_invalid_references_and_sequence(app):
    """Una línea inválida no se persiste ni deja auditoría parcial."""
    with app.app_context():
        with _actor_context():
            template = catalog.create_tax_template(
                {"name": f"Plantilla {uuid4().hex[:8]}", "company": "cacao", "template_type": "buying"}
            )
            incompatible = catalog.create_tax(
                {
                    "name": f"IVA venta {uuid4().hex[:8]}",
                    "rate": "15",
                    "tax_type": "percentage",
                    "applies_to": "sales",
                    "is_active": "on",
                }
            )
            compatible = catalog.create_tax(
                {
                    "name": f"IVA compra {uuid4().hex[:8]}",
                    "rate": "15",
                    "tax_type": "percentage",
                    "applies_to": "purchase",
                    "is_active": "on",
                }
            )
            database.session.commit()
            with pytest.raises(ValueError, match="secuencia"):
                catalog.create_tax_template_item(template.id, {"sequence": "abc", "tax_id": compatible.id})
            with pytest.raises(ValueError, match="aplicable"):
                catalog.create_tax_template_item(template.id, {"sequence": "10", "tax_id": incompatible.id})
            with pytest.raises(ValueError, match="comportamiento"):
                catalog.create_tax_template_item(
                    template.id,
                    {"sequence": "10", "tax_id": compatible.id, "behavior": "inventado"},
                )
        database.session.rollback()
        assert (
            database.session.execute(database.select(TaxTemplateItem).filter_by(tax_template_id=template.id)).first() is None
        )


def test_tax_rule_service_requires_auth_and_audits_create_update_deactivate(app):
    """Las reglas fiscales usan identidad confiable y registran cambios."""
    with app.app_context():
        values = {
            "name": f"Regla {uuid4().hex[:8]}",
            "company": "cacao",
            "concept": "iva",
            "applies_to": "sales",
            "calculation_method": "percentage",
            "rate": "15",
            "is_active": "on",
        }
        with audit_actor(None, "sin identidad"), pytest.raises(PermissionError):
            catalog.save_tax_rule(values)
        with _actor_context():
            rule = catalog.save_tax_rule(values)
            database.session.commit()
            rule_id = rule.id
            catalog.save_tax_rule({**values, "rate": "10"}, rule=rule)
            database.session.commit()
            catalog.save_tax_rule({"rate": "12"}, rule=rule, partial=True)
            database.session.commit()
            catalog.deactivate_tax_rule_authorized(rule)
            database.session.commit()
        saved = database.session.get(TaxRule, rule_id)
        assert saved is not None
        assert saved.rate == Decimal("12")
        assert saved.concept == "iva"
        assert saved.is_active is False
        actions = (
            database.session.execute(
                database.select(AuditTrail.action)
                .filter_by(document_type="tax_rule", document_id=rule_id)
                .order_by(AuditTrail.timestamp)
            )
            .scalars()
            .all()
        )
        assert actions == ["created", "updated", "updated", "updated"]


def test_ledger_mapping_service_is_headless_audited_and_transactional(app):
    """El alta de regla de mapeo no confirma la transacción y registra auditoría."""
    suffix = uuid4().hex[:8]
    with app.app_context():
        book_primary = database.session.execute(
            database.select(Book).where(Book.entity == "cacao", Book.is_primary.is_(True))
        ).scalar_one()
        book_secondary = Book(
            code=f"SEC{suffix}",
            name="Secundario",
            entity="cacao",
            currency="NIO",
            status="activo",
            is_primary=False,
        )
        database.session.add(book_secondary)
        database.session.flush()
        source = Accounts(entity="cacao", code=f"M{suffix}", name="Origen", active=True, enabled=True)
        target = Accounts(entity="cacao", code=f"N{suffix}", name="Destino", active=True, enabled=True)
        database.session.add_all([source, target])
        database.session.commit()
        values = {
            "source_book": book_primary.code,
            "target_book": book_secondary.code,
            "source_account_id": str(source.id),
            "target_account_id": str(target.id),
            "description": "Mapeo",
        }
        with audit_actor(None, "sin identidad"), pytest.raises(PermissionError):
            catalog.save_ledger_mapping_rule(values)
        with _actor_context():
            rule = catalog.save_ledger_mapping_rule(values)
            assert rule.id is not None
            database.session.rollback()
        assert (
            database.session.execute(
                database.select(LedgerMappingRule).filter_by(
                    source_book=book_primary.code, target_book=book_secondary.code, source_account_id=source.id
                )
            ).first()
            is None
        )
        with _actor_context():
            rule = catalog.save_ledger_mapping_rule(values)
            database.session.commit()
            rule_id = rule.id
            with pytest.raises(LedgerMappingError):
                catalog.save_ledger_mapping_rule(values)
            database.session.rollback()
            catalog.deactivate_ledger_mapping_rule_authorized(rule_id)
            database.session.commit()
        saved = database.session.get(LedgerMappingRule, rule_id)
        assert saved is not None and saved.is_active is False


def test_item_price_service_matches_web_and_preserves_criteria(app, authenticated_client):
    """Alta y edición de precio replican la vista sin tocar criterios omitidos."""
    suffix = uuid4().hex[:8]
    with app.app_context():
        item, price_list = _price_references()
        item_code, price_list_id = item.code, price_list.id
        other_list = PriceList(
            name=f"Lista servicio {suffix}",
            company="cacao",
            currency="NIO",
            is_selling=True,
            is_active=True,
        )
        database.session.add(other_list)
        database.session.commit()
        other_list_id = other_list.id
    response = authenticated_client("admin").post(
        "/settings/item-prices",
        data={
            "price_list_id": price_list_id,
            "item_code": item_code,
            "uom": None,
            "price": "10",
            "min_qty": "2",
            "valid_from": "2026-01-01",
            "valid_upto": "2026-12-31",
        },
    )
    assert response.status_code == 302
    with app.app_context():
        admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        with audit_actor(str(admin.id), admin.name):
            created = prices.create_item_price(
                {
                    "price_list_id": other_list_id,
                    "item_code": item_code,
                    "uom": None,
                    "price": "10",
                    "min_qty": "2",
                    "valid_from": "2026-01-01",
                    "valid_upto": "2026-12-31",
                }
            )
            database.session.commit()
            created_id = created.id
            prices.update_item_price(
                created_id,
                {
                    "price": "12.5",
                    "expected_price": "10",
                    "min_qty": "999",
                    "valid_from": "2020-01-01",
                },
                lock_fn=lambda _price_list_id: None,
                duplicate_fn=lambda *_args, **_kwargs: None,
            )
            database.session.commit()
        web_price = database.session.execute(
            database.select(ItemPrice).filter_by(price_list_id=price_list_id, item_code=item_code)
        ).scalar_one()
        assert web_price.min_qty == Decimal("2.000000000")
        service_price = database.session.get(ItemPrice, created_id)
        assert service_price is not None
        assert service_price.price == Decimal("12.50000000")
        assert service_price.min_qty == Decimal("2.000000000")
        assert service_price.valid_from == date(2026, 1, 1)
        assert service_price.valid_upto == date(2026, 12, 31)
        events = (
            database.session.execute(
                database.select(AuditTrail.action)
                .filter_by(document_type="item_price", document_id=created_id)
                .order_by(AuditTrail.timestamp)
            )
            .scalars()
            .all()
        )
        assert events == ["created", "updated"]


def test_item_price_service_rejects_anonymous_version_conflicts_and_duplicates(app):
    """El servicio de tarifas exige actor, versión vigente y criterios únicos."""
    with app.app_context():
        item, price_list = _price_references()
        values = {
            "price_list_id": str(price_list.id),
            "item_code": item.code,
            "uom": None,
            "price": "10",
            "min_qty": "0",
        }
        with audit_actor(None, "sin identidad"), pytest.raises(PermissionError):
            prices.create_item_price(values)
        with _actor_context():
            created = prices.create_item_price(values)
            database.session.commit()
            with pytest.raises(ValueError, match="mismos criterios"):
                prices.create_item_price(values)
            database.session.rollback()
            with pytest.raises(ValueError, match="mientras editaba"):
                prices.update_item_price(
                    created.id,
                    {"price": "11", "expected_price": "9"},
                    lock_fn=lambda _price_list_id: None,
                    duplicate_fn=lambda *_args, **_kwargs: None,
                )
            database.session.rollback()
        saved = database.session.get(ItemPrice, created.id)
        assert saved is not None
        assert saved.price == Decimal("10.00000000")


def test_catalog_service_extra_reference_and_authorization_validations(app):
    """Cubre referencias opcionales, errores de autorización y búsquedas inexistentes."""
    suffix = uuid4().hex[:8]
    with app.app_context():
        account = Accounts(
            entity="cacao", code=f"TAX-{suffix}", name="Impuesto", account_type="tax", active=True, enabled=True
        )
        database.session.add(account)
        database.session.commit()
        with _actor_context():
            tax = catalog.create_tax(
                {
                    "name": f"IVA con cuenta {suffix}",
                    "rate": "15",
                    "tax_type": "percentage",
                    "applies_to": "both",
                    "account_id": str(account.id),
                    "is_active": "on",
                    "is_charge": "on",
                    "is_capitalizable": "on",
                }
            )
            assert tax.account_id == account.id
            assert tax.is_charge is True
            assert tax.is_capitalizable is True
            with pytest.raises(ValueError, match="compa..a"):
                catalog.create_tax_template({"name": "Mala", "company": "NOEXISTE", "template_type": "selling"})
            with pytest.raises(ValueError, match="moneda"):
                catalog.create_tax_template({"name": "Mala", "company": "", "currency": "ZZZ", "template_type": "selling"})
            template = catalog.create_tax_template(
                {"name": f"Plantilla {suffix}", "company": "cacao", "template_type": "selling", "is_active": True}
            )
            database.session.commit()
            with pytest.raises(LookupError):
                catalog.create_tax_template_item("missing-template", {"sequence": "10", "tax_id": tax.id})
            inactive = catalog.create_tax(
                {"name": f"IVA inactivo {suffix}", "rate": "10", "tax_type": "percentage", "applies_to": "both"}
            )
            with pytest.raises(ValueError, match="impuesto activo"):
                catalog.create_tax_template_item(template.id, {"sequence": "10", "tax_id": inactive.id})
            with pytest.raises(ValueError, match="base de c.lculo"):
                catalog.create_tax_template_item(
                    template.id, {"sequence": "10", "tax_id": tax.id, "calculation_base": "inventada"}
                )
            with pytest.raises(LookupError):
                catalog.deactivate_ledger_mapping_rule_authorized("missing-rule")
        with audit_actor(None, "sin identidad"):
            with pytest.raises(PermissionError):
                catalog.create_tax({"name": "Sin actor", "rate": "1", "tax_type": "percentage"})
            with pytest.raises(PermissionError):
                catalog.create_tax_template({"name": "Sin actor", "template_type": "selling"})
            with pytest.raises(PermissionError):
                catalog.create_tax_template_item("missing", {})
            with pytest.raises(PermissionError):
                catalog.deactivate_tax_rule_authorized(object())
            with pytest.raises(PermissionError):
                catalog.save_ledger_mapping_rule({})
            with pytest.raises(PermissionError):
                catalog.deactivate_ledger_mapping_rule_authorized("missing")
