# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Aislamiento y presentación del listado de conciliaciones AR/AP."""

from datetime import date
from decimal import Decimal

import pytest
from flask_login import login_user
from sqlalchemy import select

from cacao_accounting.contabilidad.routes import open_item_settlement_list
from cacao_accounting.database import Entity, Party, Reconciliation, ReconciliationItem, User, database


def _crear_conciliacion(identifier, party_id, module, kind, company="cacao"):
    """Registra una conciliación con su contexto de autorización."""
    reconciliation = Reconciliation(
        id=identifier, company=company, party_id=party_id, recon_date=date(2026, 5, 20), recon_type=kind
    )
    database.session.add(reconciliation)
    database.session.flush()
    database.session.add(
        ReconciliationItem(
            reconciliation_id=identifier,
            reference_type="arap_settlement_request",
            reference_id=identifier,
            amount=Decimal("25"),
            allocated_amount=Decimal("25"),
            status="reconciled",
            source_type="source_module",
            source_id=module,
            company=company,
            currency="NIO",
        )
    )
    database.session.flush()


def test_listado_renderiza_y_limita_naturaleza(entorno_contable_aislado):
    """Ventas muestra conciliaciones de clientes incluso si fueron creadas desde Bancos."""
    app = entorno_contable_aislado.app
    with app.app_context():
        party_id = database.session.execute(select(Party.id).where(Party.code == "CLI001")).scalar_one()
        _crear_conciliacion("SALES2838", party_id, "sales", "AR")
        _crear_conciliacion("CASH2838", party_id, "cash", "AR")
        _crear_conciliacion("SUPPLIER2838", party_id, "sales", "AP")
        with app.test_request_context("/accounting/open-item-settlement/list?source_module=sales"):
            login_user(database.session.execute(select(User).where(User.user == "admin")).scalar_one(), force=True)
            html = open_item_settlement_list()
        assert "SALES2838" in html
        assert "CASH2838" in html
        assert "SUPPLIER2838" not in html


def test_listado_sin_companias_autorizadas_no_expone_registros(entorno_contable_aislado, monkeypatch):
    """Un permiso de módulo sin compañía no permite ver conciliaciones."""
    from cacao_accounting import company_context

    app = entorno_contable_aislado.app
    with app.app_context():
        party_id = database.session.execute(select(Party.id).where(Party.code == "CLI001")).scalar_one()
        _crear_conciliacion("PRIVATE2838", party_id, "sales", "AR")
        monkeypatch.setattr(company_context, "authorized_company_codes", lambda _module=None: [])
        with app.test_request_context("/accounting/open-item-settlement/list?source_module=sales"):
            login_user(database.session.execute(select(User).where(User.user == "admin")).scalar_one(), force=True)
            html = open_item_settlement_list()
        assert "PRIVATE2838" not in html


def test_listado_aisla_otra_compania_en_consulta_y_filtro(entorno_contable_aislado, monkeypatch):
    """El listado excluye otra compañía y rechaza su filtro aun con un ID válido."""
    from werkzeug.exceptions import Forbidden

    from cacao_accounting import company_context

    app = entorno_contable_aislado.app
    with app.app_context():
        database.session.add(
            Entity(code="OTRA2838", name="Otra", company_name="Otra", tax_id="J-OTRA2838", currency="NIO", enabled=True)
        )
        database.session.flush()
        party_id = database.session.execute(select(Party.id).where(Party.code == "CLI001")).scalar_one()
        _crear_conciliacion("LOCAL2838", party_id, "sales", "AR")
        _crear_conciliacion("AJENA2838", party_id, "sales", "AR", company="OTRA2838")
        monkeypatch.setattr(company_context, "authorized_company_codes", lambda _module=None: ["cacao"])
        actor = database.session.execute(select(User).where(User.user == "admin")).scalar_one()
        with app.test_request_context("/accounting/open-item-settlement/list?source_module=sales"):
            login_user(actor, force=True)
            html = open_item_settlement_list()
        assert "LOCAL2838" in html
        assert "AJENA2838" not in html
        with app.test_request_context("/accounting/open-item-settlement/list?source_module=sales&company=OTRA2838"):
            login_user(actor, force=True)
            with pytest.raises(Forbidden):
                open_item_settlement_list()


def test_listado_filtra_y_pagina_conciliaciones(entorno_contable_aislado):
    """Los filtros y la paginación usan los mismos registros autorizados."""
    app = entorno_contable_aislado.app
    with app.app_context():
        party_id = database.session.execute(select(Party.id).where(Party.code == "CLI001")).scalar_one()
        for index in range(12):
            _crear_conciliacion(f"PAGE2838-{index:02}", party_id, "sales", "AR")
        actor = database.session.execute(select(User).where(User.user == "admin")).scalar_one()
        with app.test_request_context("/accounting/open-item-settlement/list?source_module=sales&page=2"):
            login_user(actor, force=True)
            html = open_item_settlement_list()
        assert "PAGE2838-00" in html
        assert "PAGE2838-11" not in html
        with app.test_request_context("/accounting/open-item-settlement/list?source_module=sales&estado=draft"):
            login_user(actor, force=True)
            html = open_item_settlement_list()
        assert "PAGE2838-00" not in html
        assert "Sin conciliaciones registradas" in html


def test_no_revertir_conciliacion_sin_partidas(entorno_contable_aislado):
    """La evidencia incompleta no puede presentarse como una reversión efectiva."""
    from cacao_accounting.contabilidad.arap_settlement_service import (
        OpenItemSettlementError,
        _reconciliation_status,
        cancel_open_item_settlement,
    )

    with entorno_contable_aislado.app.app_context():
        party_id = database.session.execute(select(Party.id).where(Party.code == "CLI001")).scalar_one()
        _crear_conciliacion("INCOMPLETA2838", party_id, "sales", "AR")
        actor_id = str(database.session.execute(select(User.id).where(User.user == "admin")).scalar_one())
        with pytest.raises(OpenItemSettlementError, match="no conserva partidas"):
            cancel_open_item_settlement(
                "INCOMPLETA2838", actor_id=actor_id, reason="Corrección", cancellation_date=date(2026, 5, 20)
            )
        assert _reconciliation_status("INCOMPLETA2838") == "reconciled"
