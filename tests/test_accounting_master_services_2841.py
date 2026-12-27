# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Operaciones de maestros de Contabilidad por servicios y por la web (#2841)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from cacao_accounting.contabilidad import master_data_service as masters
from cacao_accounting.database import (
    Accounts,
    AuditTrail,
    Book,
    CostCenter,
    Currency,
    Entity,
    LedgerMappingRule,
    NamingSeries,
    Project,
    Sequence,
    SeriesExternalCounterMap,
    SeriesSequenceMap,
    Unit,
    User,
    UserCompanyAccess,
    database,
)
from cacao_accounting.internal_control_service import audit_actor


def _suffix() -> str:
    """Devuelve un sufijo alfanumérico corto y único por ejecución."""
    return uuid4().hex[:6].upper()


@pytest.fixture
def admin_actor(app):
    """Actor administrador real con acceso concedido a la compañía de prueba."""
    with app.app_context():
        user = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        return str(user.id), user.name


@pytest.fixture
def denied_actor(app):
    """Usuario real sin permisos contables ni concesiones de compañía."""
    with app.app_context():
        user = database.session.execute(database.select(User).filter_by(user="no_access")).scalar_one()
        return str(user.id), user.name


def _audits(document_type: str, document_id: str, action: str | None = None) -> list[AuditTrail]:
    """Consulta los eventos de auditoría de un documento."""
    query = database.select(AuditTrail).where(
        AuditTrail.document_type == document_type,
        AuditTrail.document_id == document_id,
    )
    if action:
        query = query.where(AuditTrail.action == action)
    return list(database.session.execute(query.order_by(AuditTrail.timestamp, AuditTrail.id)).scalars())


def _currency(code: str | None = None) -> str:
    """Crea una moneda directa para escenarios que requieren una inactiva."""
    code = code or f"T{_suffix()}"[:6]
    database.session.add(Currency(code=code, name=f"Moneda {code}", decimals=2, active=True, default=False))
    database.session.flush()
    return code


def test_currency_service_create_edit_partial_toggle_and_audit(app, admin_actor, authenticated_client):
    """Moneda: alta, edición parcial, toggle, auditoría y paridad web."""
    code = f"C{_suffix()}"[:6]
    other = f"D{_suffix()}"[:6]
    with app.app_context():
        with audit_actor(*admin_actor):
            currency = masters.nueva_moneda(
                {"code": code, "name": "Moneda Servicio", "decimals": "3", "active": True, "default": False}
            )
            database.session.commit()
            assert (currency.code, currency.name, currency.decimals, currency.active, currency.default) == (
                code,
                "Moneda Servicio",
                3,
                True,
                False,
            )
            event = _audits("currency", currency.id, "created")[0]
            assert event.actor_name == admin_actor[1]
            assert admin_actor[0] in (event.comment or "")

            updated = masters.editar_moneda(code, {"name": "Moneda Editada"}, partial=True)
            database.session.commit()
            assert (updated.name, updated.decimals, updated.active, updated.default) == (
                "Moneda Editada",
                3,
                True,
                False,
            )
            update_event = _audits("currency", updated.id, "updated")[0]
            assert update_event.actor_user_id == admin_actor[0]

            toggled = masters.currency_toggle_active(code)
            database.session.commit()
            assert toggled.active is False
            assert len(_audits("currency", toggled.id, "updated")) == 2

        with audit_actor(*admin_actor):
            with pytest.raises(ValueError, match="El código de moneda ya existe"):
                masters.nueva_moneda({"code": code, "name": "Duplicada", "decimals": 2, "active": True, "default": False})
            database.session.rollback()
            assert database.session.execute(database.select(Currency).filter_by(code=code)).scalars().all() == [currency]

            other_currency = _currency(other)
            database.session.commit()
            masters.editar_moneda(other_currency, {"name": "Borrador"}, partial=True)
            database.session.rollback()
            assert (
                database.session.execute(database.select(Currency).filter_by(code=other_currency)).scalar_one().name
                == f"Moneda {other_currency}"
            )

    web_code = f"W{_suffix()}"[:6]
    response = authenticated_client("admin").post(
        "/accounting/currency/new",
        data={"code": web_code, "name": "Moneda Web", "decimals": "2", "active": "y"},
    )
    assert response.status_code == 302
    with app.app_context():
        web_currency = database.session.execute(database.select(Currency).filter_by(code=web_code)).scalar_one()
        assert (web_currency.name, web_currency.decimals, web_currency.active) == ("Moneda Web", 2, True)
        assert len(_audits("currency", web_currency.id, "created")) == 1


def test_currency_service_requires_actor_and_rejects_invalid_values(app, admin_actor, denied_actor):
    """Moneda: identidad obligatoria, permisos y validación antes de persistir."""
    with app.app_context():
        with audit_actor(None, "anónimo"), pytest.raises(PermissionError):
            masters.nueva_moneda({"code": f"X{_suffix()}"[:6], "name": "Sin actor", "decimals": 2})
        with audit_actor(*denied_actor), pytest.raises(PermissionError):
            masters.nueva_moneda({"code": f"X{_suffix()}"[:6], "name": "Sin permiso", "decimals": 2})
        with audit_actor(*admin_actor):
            with pytest.raises(ValueError, match="precisión decimal es obligatoria"):
                masters.nueva_moneda({"code": f"X{_suffix()}"[:6], "name": "Sin decimales", "decimals": ""})
            with pytest.raises(ValueError, match="entre 0 y 8"):
                masters.nueva_moneda({"code": f"X{_suffix()}"[:6], "name": "Precisión inválida", "decimals": 9})
            with pytest.raises(ValueError, match="debe permanecer activa"):
                masters.nueva_moneda({"code": f"X{_suffix()}"[:6], "name": "Default inactiva", "decimals": 2, "default": True})


def test_entity_service_create_edit_toggle_partial_and_audit(app, admin_actor):
    """Compañía: alta con configuración y accesos, edición parcial y activación."""
    from cacao_accounting.runtime_mode import force_single_entity

    if force_single_entity():
        pytest.skip("La creación de una segunda compañía no aplica en modo escritorio.")
    code = f"E{_suffix()}"
    tax_id = f"T{_suffix()}"
    with app.app_context():
        with audit_actor(*admin_actor):
            entity = masters.nueva_entidad(
                {
                    "id": code,
                    "razon_social": f"Empresa {code}",
                    "nombre_comercial": "Comercial Original",
                    "id_fiscal": tax_id,
                    "moneda": "NIO",
                    "pais": "NI",
                    "tipo_entidad": "Sociedad Anonima",
                },
                catalogo_tipo="en_cero",
                country="NI",
                idioma="es",
                status="activo",
                default=False,
            )
            database.session.commit()
            assert entity.code == code
            assert database.session.execute(
                database.select(UserCompanyAccess).filter_by(user_id=admin_actor[0], company_code=code)
            ).scalar_one()
            event = _audits("entity", entity.id, "created")[0]
            assert event.actor_user_id == admin_actor[0]
            assert code in (event.after_json or "")

            edited = masters.editar_entidad(code, {"nombre_comercial": "Comercial Editada"}, partial=True)
            database.session.commit()
            assert (edited.name, edited.tax_id, edited.enabled) == ("Comercial Editada", tax_id, True)
            assert _audits("entity", entity.id, "updated")[0].actor_user_id == admin_actor[0]

            with pytest.raises(ValueError, match="Ya existe otra entidad"):
                masters.editar_entidad(
                    code,
                    {"id_fiscal": tax_id, "razon_social": "Cacao Accounting SA"},
                )
            database.session.rollback()
            unchanged = database.session.execute(database.select(Entity).filter_by(code=code)).scalar_one()
            assert unchanged.name == "Comercial Editada"

            inactive = masters.inactivar_entidad(entity.id)
            database.session.commit()
            assert (inactive.enabled, inactive.status) == (False, "inactivo")
            active = masters.activar_entidad(entity.id)
            database.session.commit()
            assert active.enabled is True


def test_entity_service_authorization_and_desktop_single_entity(app, admin_actor, denied_actor, monkeypatch):
    """Compañía: permisos de actor, escritura global y límite de escritorio."""
    with app.app_context():
        with audit_actor(*denied_actor), pytest.raises(PermissionError):
            masters.editar_entidad("cacao", {"nombre_comercial": "Sin permiso"}, partial=True)
        with audit_actor(*admin_actor):
            from cacao_accounting.runtime_mode import force_single_entity

            if force_single_entity():
                # En escritorio la guarda de una sola compañía se evalúa antes
                # de la validación de datos incompletos.
                with pytest.raises(ValueError, match="solo se permite una compa"):
                    masters.nueva_entidad({"id": f"E{_suffix()}"}, catalogo_tipo="en_cero", idioma="es")
            else:
                with pytest.raises(ValueError, match="son incompletos"):
                    masters.nueva_entidad({"id": f"E{_suffix()}"}, catalogo_tipo="en_cero", idioma="es")
            original = database.session.execute(database.select(Entity.id).filter_by(code="cacao")).scalar_one()
            updated = masters.predeterminar_entidad(original)
            database.session.commit()
            assert updated.default is True
        monkeypatch.setattr(masters, "force_single_entity", lambda: True)
        with audit_actor(*admin_actor), pytest.raises(ValueError, match="solo se permite una compañía"):
            masters.nueva_entidad(
                {
                    "id": f"F{_suffix()}",
                    "razon_social": "Otra",
                    "id_fiscal": f"J{_suffix()}",
                    "moneda": "NIO",
                    "pais": "NI",
                    "tipo_entidad": "Sociedad Anonima",
                },
                catalogo_tipo="en_cero",
                idioma="es",
            )


def test_unit_service_create_edit_partial_hierarchy_and_rollback(app, admin_actor, authenticated_client):
    """Unidad de negocio: alta, edición parcial, jerarquía, rollback y web."""
    parent_code = f"UP{_suffix()}"[:10]
    child_code = f"UC{_suffix()}"[:10]
    web_code = f"UW{_suffix()}"[:10]
    with app.app_context():
        with audit_actor(*admin_actor):
            parent = masters.nueva_unidad(
                {"id": parent_code, "nombre": "Unidad Padre", "entidad": "cacao", "habilitado": True}
            )
            database.session.flush()
            child = masters.nueva_unidad(
                {
                    "id": child_code,
                    "nombre": "Unidad Hija",
                    "entidad": "cacao",
                    "parent_id": parent.id,
                    "habilitado": True,
                }
            )
            database.session.commit()
            assert child.parent_id == parent.id
            assert _audits("unit", child.id, "created")[0].actor_user_id == admin_actor[0]

            updated = masters.editar_unidad(child.id, {"nombre": "Unidad Hija Editada"}, partial=True)
            database.session.commit()
            assert (updated.name, updated.parent_id, updated.enabled) == ("Unidad Hija Editada", parent.id, True)
            assert _audits("unit", child.id, "updated")[0].actor_user_id == admin_actor[0]

            with pytest.raises(ValueError, match="código .* ya existe"):
                masters.nueva_unidad({"id": parent_code, "nombre": "Duplicada", "entidad": "cacao"})
            rollback_code = f"UR{_suffix()}"[:10]
            masters.nueva_unidad({"id": rollback_code, "nombre": "Sin confirmar", "entidad": "cacao"})
            database.session.rollback()
            assert database.session.execute(database.select(Unit).filter_by(code=rollback_code)).scalar_one_or_none() is None

            with pytest.raises(ValueError, match="El registro padre seleccionado no existe"):
                masters.nueva_unidad(
                    {
                        "id": f"UX{_suffix()}"[:10],
                        "nombre": "Padre inexistente",
                        "entidad": "cacao",
                        "parent_id": "NO-EXISTE",
                    }
                )
            with pytest.raises(ValueError, match="código .* ya existe"):
                masters.nueva_unidad({"id": parent_code, "nombre": "Duplicada", "entidad": "cacao"})
            from cacao_accounting.runtime_mode import force_single_entity

            if not force_single_entity():
                with pytest.raises(PermissionError):
                    masters.nueva_unidad({"id": f"UE{_suffix()}"[:10], "nombre": "Ajena", "entidad": "alpha"})

    response = authenticated_client("admin").post(
        "/accounting/unit/new",
        data={"id": web_code, "nombre": "Unidad Web", "entidad": "cacao", "habilitado": "on"},
    )
    assert response.status_code == 302
    with app.app_context():
        web_unit = database.session.execute(database.select(Unit).filter_by(code=web_code)).scalar_one()
        assert (web_unit.entity, web_unit.enabled) == ("cacao", True)
        assert _audits("unit", web_unit.id, "created")[0].actor_user_id == admin_actor[0]


def test_book_service_create_edit_partial_history_guard_and_audit(app, admin_actor):
    """Libro contable: alta, edición parcial, unicidad global e historial."""
    code = f"B{_suffix()}"[:10]
    with app.app_context():
        with audit_actor(*admin_actor):
            book = masters.nuevo_libro(
                {
                    "id": code,
                    "nombre": "Libro Servicio",
                    "entidad": "cacao",
                    "moneda": "NIO",
                    "estado": "activo",
                }
            )
            database.session.commit()
            assert _audits("book", book.id, "created")[0].actor_user_id == admin_actor[0]
            updated = masters.editar_libro(code, {"nombre": "Libro Editado"}, partial=True)
            database.session.commit()
            assert (updated.name, updated.entity, updated.currency, updated.status) == (
                "Libro Editado",
                "cacao",
                "NIO",
                "activo",
            )
            assert _audits("book", book.id, "updated")[0].actor_user_id == admin_actor[0]

            database.session.add(
                LedgerMappingRule(
                    source_book="DEFAULT_BOOK",
                    target_book=code,
                    rule_description="Regla vigente",
                    is_active=True,
                )
            )
            database.session.commit()
            with pytest.raises(ValueError, match="historial contable"):
                masters.editar_libro(code, {"nombre": "No permitido"}, partial=True)
            database.session.rollback()
            assert database.session.execute(database.select(Book).filter_by(code=code)).scalar_one().name == "Libro Editado"

            with pytest.raises(ValueError, match="código .* ya existe"):
                masters.nuevo_libro(
                    {"id": code, "nombre": "Duplicado", "entidad": "cacao", "moneda": "NIO", "estado": "activo"}
                )
            with pytest.raises(ValueError, match="moneda .* inactiva|moneda indicada"):
                masters.nuevo_libro(
                    {
                        "id": f"BC{_suffix()}"[:10],
                        "nombre": "Moneda inexistente",
                        "entidad": "cacao",
                        "moneda": "ZZZ",
                        "estado": "activo",
                    }
                )


def test_account_service_create_edit_partial_rules_and_audit(app, admin_actor):
    """Cuenta contable: alta, edición parcial, clasificación, jerarquía y auditoría."""
    code = f"A{_suffix()}"
    parent_code = f"G{_suffix()}"
    child_code = f"H{_suffix()}"
    with app.app_context():
        with audit_actor(*admin_actor):
            account = masters.nueva_cuenta(
                {
                    "code": code,
                    "name": "Cuenta Servicio",
                    "entidad": "cacao",
                    "grupo": False,
                    "padre": None,
                    "clasificacion": "asset",
                    "account_type": "asset",
                    "currency": None,
                    "activo": True,
                }
            )
            database.session.commit()
            assert _audits("accounts", account.id, "created")[0].actor_user_id == admin_actor[0]
            updated = masters.editar_cuenta(account.id, {"name": "Cuenta Editada"}, partial=True)
            database.session.commit()
            assert (updated.name, updated.classification, updated.account_type, updated.active) == (
                "Cuenta Editada",
                "asset",
                "asset",
                True,
            )
            assert _audits("accounts", account.id, "updated")[0].actor_user_id == admin_actor[0]

            with pytest.raises(ValueError, match="Clasificación no permitida"):
                masters.nueva_cuenta(
                    {
                        "code": f"X{_suffix()}",
                        "name": "Clasificación inválida",
                        "entidad": "cacao",
                        "clasificacion": "inventada",
                        "activo": True,
                    }
                )
            with pytest.raises(ValueError, match="código .* ya existe"):
                masters.nueva_cuenta(
                    {"code": code, "name": "Duplicada", "entidad": "cacao", "clasificacion": "asset", "activo": True}
                )

            parent = masters.nueva_cuenta(
                {
                    "code": parent_code,
                    "name": "Grupo Padre",
                    "entidad": "cacao",
                    "grupo": True,
                    "clasificacion": "asset",
                    "account_type": "asset",
                    "activo": True,
                }
            )
            database.session.flush()
            child = masters.nueva_cuenta(
                {
                    "code": child_code,
                    "name": "Cuenta Hija",
                    "entidad": "cacao",
                    "grupo": False,
                    "padre": parent.code,
                    "clasificacion": "asset",
                    "account_type": "asset",
                    "activo": True,
                }
            )
            database.session.commit()
            assert child.parent == parent.code
            with pytest.raises(ValueError, match="quitar la condición de grupo"):
                masters.editar_cuenta(parent.id, {"grupo": False}, partial=True)
            database.session.rollback()
            assert database.session.get(Accounts, parent.id).group is True


def test_cost_center_service_create_edit_partial_default_and_audit(app, admin_actor):
    """Centro de costo: alta, edición parcial, default único y auditoría."""
    code = f"CC{_suffix()}"[:10]
    second = f"CD{_suffix()}"[:10]
    with app.app_context():
        with audit_actor(*admin_actor):
            center = masters.nuevo_centro_costo(
                {
                    "id": code,
                    "nombre": "Centro Servicio",
                    "entidad": "cacao",
                    "activo": True,
                    "predeterminado": False,
                    "grupo": False,
                    "padre": None,
                }
            )
            database.session.commit()
            assert _audits("cost_center", center.id, "created")[0].actor_user_id == admin_actor[0]
            expected_default = bool(center.default)
            updated = masters.editar_centro_costo(center.id, {"nombre": "Centro Editado"}, partial=True)
            database.session.commit()
            assert (updated.name, updated.active, updated.group, bool(updated.default)) == (
                "Centro Editado",
                True,
                False,
                expected_default,
            )
            assert _audits("cost_center", center.id, "updated")[0].actor_user_id == admin_actor[0]

            preferred = masters.nuevo_centro_costo(
                {
                    "id": second,
                    "nombre": "Centro Predeterminado",
                    "entidad": "cacao",
                    "activo": True,
                    "predeterminado": False,
                    "grupo": False,
                    "padre": None,
                }
            )
            database.session.commit()
            masters.editar_centro_costo(preferred.id, {"predeterminado": True}, partial=True)
            database.session.commit()
            defaults = (
                database.session.execute(database.select(CostCenter).filter_by(entity="cacao", default=True)).scalars().all()
            )
            assert [row.id for row in defaults] == [preferred.id]
            with pytest.raises(ValueError, match="predeterminado"):
                masters.editar_centro_costo(preferred.id, {"predeterminado": False}, partial=True)
            with pytest.raises(ValueError, match="código .* ya existe"):
                masters.nuevo_centro_costo({"id": code, "nombre": "Duplicado", "entidad": "cacao", "activo": True})


def test_project_service_create_edit_partial_dates_and_audit(app, admin_actor):
    """Proyecto: alta, edición parcial, fechas, presupuesto y auditoría."""
    code = f"P{_suffix()}"[:10]
    with app.app_context():
        with audit_actor(*admin_actor):
            project = masters.nuevo_proyecto(
                {
                    "id": code,
                    "nombre": "Proyecto Servicio",
                    "entidad": "cacao",
                    "parent_id": None,
                    "inicio": "2095-01-01",
                    "fin": "2095-12-31",
                    "presupuesto": "150.50",
                    "habilitado": True,
                    "status": "open",
                    "capitalizable": False,
                    "capitalization_account_id": None,
                }
            )
            database.session.commit()
            assert (project.budget, project.budget_currency_code, project.enabled) == (
                Decimal("150.50"),
                "NIO",
                True,
            )
            assert _audits("project", project.id, "created")[0].actor_user_id == admin_actor[0]
            updated = masters.editar_proyecto(project.id, {"nombre": "Proyecto Editado"}, partial=True)
            database.session.commit()
            assert (updated.name, updated.start, updated.end, updated.budget) == (
                "Proyecto Editado",
                date(2095, 1, 1),
                date(2095, 12, 31),
                Decimal("150.50"),
            )
            assert _audits("project", project.id, "updated")[0].actor_user_id == admin_actor[0]
            with pytest.raises(ValueError, match="fecha fin no puede ser anterior"):
                masters.editar_proyecto(
                    project.id,
                    {"inicio": date(2095, 6, 1), "fin": date(2095, 5, 1)},
                    partial=True,
                )
            database.session.rollback()
            assert database.session.get(Project, project.id).name == "Proyecto Editado"
            with pytest.raises(ValueError, match="padre seleccionado no existe"):
                masters.nuevo_proyecto(
                    {
                        "id": f"Q{_suffix()}"[:10],
                        "nombre": "Padre inválido",
                        "entidad": "cacao",
                        "parent_id": "NO-EXISTE",
                        "status": "open",
                    }
                )


def test_fiscal_year_and_period_services_partial_overlap_and_audit(app, admin_actor, denied_actor):
    """Año fiscal y período: altas, ediciones parciales, solape y auditoría."""
    year_name = f"FY{_suffix()}"
    period_name = f"PER{_suffix()}"
    with app.app_context():
        with audit_actor(*admin_actor):
            fiscal_year = masters.fiscal_year_new(
                {
                    "id": year_name,
                    "entidad": "cacao",
                    "inicio": "2091-01-01",
                    "fin": "2091-12-31",
                    "cerrado": False,
                }
            )
            database.session.commit()
            assert _audits("fiscal_year", fiscal_year.id, "created")[0].actor_user_id == admin_actor[0]
            edited_year = masters.fiscal_year_edit(fiscal_year.id, {"cerrado": True}, partial=True)
            database.session.commit()
            assert (edited_year.name, edited_year.is_closed, edited_year.year_start_date) == (
                year_name,
                True,
                date(2091, 1, 1),
            )
            assert _audits("fiscal_year", fiscal_year.id, "updated")[0].actor_user_id == admin_actor[0]
            with pytest.raises(ValueError, match="se superpone"):
                masters.fiscal_year_new(
                    {
                        "id": f"FZ{_suffix()}",
                        "entidad": "cacao",
                        "inicio": "2091-06-01",
                        "fin": "2092-05-31",
                    }
                )
            with pytest.raises(ValueError, match="12 meses"):
                masters.fiscal_year_new(
                    {
                        "id": f"FL{_suffix()}",
                        "entidad": "cacao",
                        "inicio": "2093-01-01",
                        "fin": "2094-06-30",
                    }
                )

            period = masters.accounting_period_new(
                {
                    "entidad": "cacao",
                    "fiscal_year": fiscal_year.id,
                    "nombre": period_name,
                    "habilitado": True,
                    "inicio": "2091-01-01",
                    "fin": "2091-01-31",
                }
            )
            database.session.commit()
            assert (period.name, period.enabled, period.status) == (
                period_name,
                True,
                "habilitado_abierto",
            )
            assert _audits("accounting_period", period.id, "created")[0].actor_user_id == admin_actor[0]
            edited_period = masters.accounting_period_edit(period.id, {"nombre": "Periodo Editado"}, partial=True)
            database.session.commit()
            assert (edited_period.name, edited_period.start, edited_period.end, edited_period.status) == (
                "Periodo Editado",
                date(2091, 1, 1),
                date(2091, 1, 31),
                "habilitado_abierto",
            )
            assert _audits("accounting_period", period.id, "updated")[0].actor_user_id == admin_actor[0]
            with pytest.raises(ValueError, match="se superpone"):
                masters.accounting_period_new(
                    {
                        "entidad": "cacao",
                        "fiscal_year": fiscal_year.id,
                        "nombre": f"Solapado{_suffix()}",
                        "habilitado": True,
                        "inicio": "2091-01-15",
                        "fin": "2091-02-15",
                    }
                )
            period.is_closed = True
            database.session.commit()
            with pytest.raises(ValueError, match="Reabralo antes de modificar"):
                masters.accounting_period_edit(period.id, {"nombre": "No permitido"}, partial=True)
        with audit_actor(*denied_actor), pytest.raises(PermissionError):
            masters.accounting_period_new(
                {
                    "entidad": "cacao",
                    "fiscal_year": fiscal_year.id,
                    "nombre": "Sin permiso",
                    "habilitado": True,
                    "inicio": "2091-03-01",
                    "fin": "2091-03-31",
                }
            )


def test_exchange_rate_service_create_edit_partial_and_audit(app, admin_actor):
    """Tasa de cambio: alta, edición parcial, duplicados, monedas y auditoría."""
    with app.app_context():
        with audit_actor(*admin_actor):
            rate = masters.nueva_tasa_cambio({"origin": "USD", "destination": "NIO", "rate": "36.5", "date": "2094-01-10"})
            database.session.commit()
            assert (rate.origin, rate.destination, rate.rate, rate.date) == (
                "USD",
                "NIO",
                Decimal("36.500000000"),
                date(2094, 1, 10),
            )
            assert _audits("exchange_rate", rate.id, "created")[0].actor_user_id == admin_actor[0]
            updated = masters.editar_tasa_cambio(rate.id, {"rate": "37.25"}, partial=True)
            database.session.commit()
            assert (updated.origin, updated.destination, updated.rate, updated.date) == (
                "USD",
                "NIO",
                Decimal("37.250000000"),
                date(2094, 1, 10),
            )
            assert _audits("exchange_rate", rate.id, "updated")[0].actor_user_id == admin_actor[0]
            with pytest.raises(ValueError, match="Ya existe una tasa de cambio"):
                masters.nueva_tasa_cambio({"origin": "USD", "destination": "NIO", "rate": "38", "date": "2094-01-10"})
            with pytest.raises(ValueError, match="deben ser diferentes"):
                masters.nueva_tasa_cambio({"origin": "NIO", "destination": "NIO", "rate": "1", "date": "2094-01-11"})
            with pytest.raises(ValueError, match="moneda indicada no existe"):
                masters.nueva_tasa_cambio({"origin": "ZZZ", "destination": "NIO", "rate": "1", "date": "2094-01-11"})


def test_naming_series_service_create_edit_toggle_and_audit(app, admin_actor):
    """Serie de numeración: alta, edición parcial, predeterminada, activación y auditoría."""
    name = f"SERIE-{_suffix()}"
    other_name = f"OTRA-{_suffix()}"
    with app.app_context():
        with audit_actor(*admin_actor):
            series = masters.naming_series_new(
                {
                    "nombre": name,
                    "entity_type": "sales_invoice",
                    "company": "cacao",
                    "prefix_template": "INV-*YYYY*-*MM*-",
                    "current_value": 4,
                    "increment": 2,
                    "padding": 6,
                    "reset_policy": "monthly",
                    "is_active": True,
                    "is_default": False,
                }
            )
            database.session.commit()
            sequence_id = database.session.execute(
                database.select(SeriesSequenceMap.sequence_id).filter_by(naming_series_id=series.id)
            ).scalar_one()
            sequence = database.session.get(Sequence, sequence_id)
            assert (sequence.current_value, sequence.increment, sequence.padding, sequence.reset_policy) == (
                4,
                2,
                6,
                "monthly",
            )
            created_event = _audits("naming_series", series.id, "created")[0]
            assert created_event.actor_user_id == admin_actor[0]
            assert name in (created_event.after_json or "")

            with pytest.raises(ValueError, match="token de mes"):
                masters.naming_series_edit(series.id, {"prefix_template": "INV-*YYYY*-"}, partial=True)
            database.session.rollback()

            edited = masters.naming_series_edit(series.id, {"nombre": f"{name}-EDIT"}, partial=True)
            database.session.commit()
            assert (edited.name, edited.prefix_template, edited.entity_type) == (
                f"{name}-EDIT",
                "INV-*YYYY*-*MM*-",
                "sales_invoice",
            )
            assert _audits("naming_series", series.id, "updated")[0].actor_user_id == admin_actor[0]

            second = masters.naming_series_new(
                {
                    "nombre": other_name,
                    "entity_type": "sales_invoice",
                    "company": "cacao",
                    "prefix_template": "OTR-*YYYY*-",
                    "current_value": 0,
                    "increment": 1,
                    "padding": 5,
                    "reset_policy": "yearly",
                    "is_active": True,
                    "is_default": False,
                }
            )
            database.session.commit()
            masters.naming_series_toggle_default(second.id)
            database.session.commit()
            assert database.session.get(NamingSeries, second.id).is_default is True
            assert database.session.get(NamingSeries, series.id).is_default is False
            masters.naming_series_toggle_active(second.id)
            database.session.commit()
            toggled = database.session.get(NamingSeries, second.id)
            assert (toggled.is_active, toggled.is_default) == (False, False)
            assert masters.naming_series_delete(series.id) is True
            database.session.commit()
            assert database.session.get(NamingSeries, series.id) is None


def test_external_counter_service_create_edit_partial_mapping_and_audit(app, admin_actor):
    """Contador externo: alta, edición parcial, mapeos, last_used y auditoría."""
    name = f"CONT-{_suffix()}"
    with app.app_context():
        with audit_actor(*admin_actor):
            series = masters.naming_series_new(
                {
                    "nombre": f"SER-{_suffix()}",
                    "entity_type": "bank_payment",
                    "company": "cacao",
                    "prefix_template": "PAG-*YYYY*-",
                    "current_value": 0,
                    "increment": 1,
                    "padding": 5,
                    "reset_policy": "yearly",
                    "is_active": True,
                    "is_default": False,
                }
            )
            database.session.flush()
            counter = masters.external_counter_new(
                {
                    "company": "cacao",
                    "name": name,
                    "counter_type": "checkbook",
                    "prefix": "CHK-",
                    "last_used": 10,
                    "padding": 4,
                    "is_active": True,
                    "description": "Chequera",
                    "naming_series_id": series.id,
                }
            )
            database.session.commit()
            mapping = database.session.execute(
                database.select(SeriesExternalCounterMap).filter_by(external_counter_id=counter.id)
            ).scalar_one()
            assert (mapping.naming_series_id, counter.last_used) == (series.id, 10)
            assert _audits("external_counter", counter.id, "created")[0].actor_user_id == admin_actor[0]

            updated = masters.external_counter_edit(
                counter.id,
                {"name": "Contador Editado", "last_used": 999},
                partial=True,
            )
            database.session.commit()
            assert (updated.name, updated.prefix, updated.padding, updated.last_used, updated.is_active) == (
                "Contador Editado",
                "CHK-",
                4,
                10,
                True,
            )
            assert updated.naming_series_id == series.id
            assert _audits("external_counter", counter.id, "updated")[0].actor_user_id == admin_actor[0]
            toggled = masters.external_counter_toggle_active(counter.id)
            database.session.commit()
            assert toggled.is_active is False
            assert len(_audits("external_counter", counter.id, "updated")) == 2
            from cacao_accounting.runtime_mode import force_single_entity

            if not force_single_entity():
                with pytest.raises(PermissionError):
                    masters.external_counter_new(
                        {
                            "company": "alpha",
                            "name": "Ajeno",
                            "counter_type": "checkbook",
                            "padding": 5,
                            "is_active": True,
                        }
                    )


def test_cash_flow_configuration_service_validates_scope_and_permissions(app, admin_actor, denied_actor):
    """Configuración EFE: servicio valida actor, compañía y petición completa."""
    with app.app_context():
        with audit_actor(*admin_actor):
            with pytest.raises(ValueError, match="No se recibieron cuentas"):
                masters.guardar_clasificacion_flujo_efectivo("cacao", {"account_ids": []})
            with pytest.raises(ValueError, match="debe enviarse completa"):
                masters.guardar_clasificacion_flujo_efectivo(
                    "cacao", {"account_ids": ["NO-EXISTE"], "section_NO-EXISTE": "operating"}
                )
        with audit_actor(*denied_actor):
            with pytest.raises(PermissionError):
                masters.guardar_clasificacion_flujo_efectivo("cacao", {"account_ids": []})
