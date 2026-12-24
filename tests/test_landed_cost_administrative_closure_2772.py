# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2772: cierre administrativo explícito de un expediente de importación.

Una factura en borrador nunca se interpreta como importe definitivo cero.
El cierre administrativo exige motivo, fecha, responsable y confirmación
expresa cuando existen obligaciones pendientes; liquida el saldo pendiente
contra la cuenta de gasto del ítem de servicio y conserva el costo ya
capitalizado.
"""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from test_import_landed_cost_invoice_flow_2686 import (
    _flujo_cierre_contabilizado,
    _pending_net,
)

from cacao_accounting.approval_engine import approved_execution
from cacao_accounting.compras.landed_cost_closure import (
    assert_shipment_allows_new_invoice,
    post_administrative_closure,
    prepare_administrative_closure,
)
from cacao_accounting.contabilidad.posting_service import PostingError, submit_document
from cacao_accounting.database import (
    AuditTrail,
    CacaoConfig,
    GLEntry,
    ImportLandedCost,
    ImportLandedCostAdministrativeClosure,
    ImportLandedCostChargeClosure,
    Modules,
    PurchaseInvoice,
    Roles,
    RolesAccess,
    RolesUser,
    StockBin,
    StockLedgerEntry,
    User,
    UserCompanyAccess,
    database,
)
from cacao_accounting.internal_control_service import audit_actor

CIERRE = date(2026, 5, 25)


def _net_by_book(voucher_id: str, account_id: str) -> dict[str, Decimal]:
    """Return debit-minus-credit for one account inside a voucher per book."""
    rows = database.session.execute(
        select(GLEntry.ledger_id, func.coalesce(func.sum(GLEntry.debit - GLEntry.credit), 0))
        .where(GLEntry.voucher_id == voucher_id, GLEntry.account_id == account_id)
        .group_by(GLEntry.ledger_id)
    ).all()
    return {str(ledger_id): Decimal(str(amount)) for ledger_id, amount in rows}


def _account_net_by_book(account_id: str) -> dict[str, Decimal]:
    """Return debit-minus-credit for one account across all its GL entries per book."""
    rows = database.session.execute(
        select(GLEntry.ledger_id, func.coalesce(func.sum(GLEntry.debit - GLEntry.credit), 0))
        .where(GLEntry.account_id == account_id)
        .group_by(GLEntry.ledger_id)
    ).all()
    return {str(ledger_id): Decimal(str(amount)) for ledger_id, amount in rows}


def _stock_value(ids: dict[str, str]) -> Decimal:
    """Return the receipt warehouse stock value."""
    return Decimal(
        str(
            database.session.execute(
                select(StockBin.stock_value).filter_by(
                    company="cacao", item_code=ids["item_code"], warehouse=ids["warehouse_code"]
                )
            ).scalar_one()
        )
    )


def _create_user_with_permissions(
    *,
    user_id: str,
    role_name: str,
    approve: bool,
) -> User:
    """Create a company user with purchases access and the requested approval flag."""
    module = database.session.execute(select(Modules).filter_by(module="purchases")).scalar_one()
    role = Roles(name=role_name, note=role_name)
    database.session.add(role)
    database.session.flush()
    database.session.add(
        RolesAccess(
            rol_id=role.id,
            module_id=module.id,
            access=True,
            view=True,
            edit=True,
            approve=approve,
        )
    )
    user = User(
        id=user_id,
        user=user_id,
        name=f"Usuario {user_id}",
        password=b"x",
        active=True,
        company="cacao",
        classification="user",
    )
    database.session.add(user)
    database.session.flush()
    database.session.add_all(
        [
            RolesUser(user_id=user.id, role_id=role.id, active=True),
            UserCompanyAccess(user_id=user.id, company_code="cacao"),
        ]
    )
    database.session.commit()
    return user


def _client_for(env, user: User):
    """Build an authenticated test client for one user."""
    from flask import g

    g.pop("_login_user", None)
    client = env.app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = str(user.id)
        session["_auth_version"] = user.auth_version
        session["_fresh"] = True
    return client


def test_cierre_administrativo_exige_confirmacion_con_borrador_y_liquida_puente(
    entorno_contable_aislado,
):
    """A draft bill is not final zero; explicit confirmation settles the pending balance."""
    env = entorno_contable_aislado
    ids = _flujo_cierre_contabilizado(env, invoice_amount=Decimal("70"), post_invoice=False)
    with env.app.app_context():
        actor = database.session.get(User, ids["actor_id"])
        shipment = database.session.get(ImportLandedCost, ids["landed_cost_id"])
        draft_invoice = database.session.get(PurchaseInvoice, ids["invoice_id"])
        assert shipment is not None and draft_invoice is not None
        assert draft_invoice.docstatus == 0
        stock_before = _stock_value(ids)
        pending_before = _account_net_by_book(ids["pending_account_id"])
        assert pending_before and set(pending_before.values()) == {Decimal("-100")}
        gl_before = database.session.execute(select(func.count(GLEntry.id))).scalar_one()

        with pytest.raises(ValueError, match="confirme expresamente"):
            prepare_administrative_closure(
                ids["landed_cost_id"],
                posting_date=CIERRE,
                reason="No habrá factura definitiva",
                confirmed_no_obligation=False,
                actor_user_id=actor.id,
            )
        database.session.rollback()
        assert (
            database.session.execute(
                select(ImportLandedCostAdministrativeClosure).filter_by(import_landed_cost_id=ids["landed_cost_id"])
            )
            .scalars()
            .all()
            == []
        )
        assert _account_net_by_book(ids["pending_account_id"]) == pending_before
        assert _stock_value(ids) == stock_before

        closure, created = prepare_administrative_closure(
            ids["landed_cost_id"],
            posting_date=CIERRE,
            reason="No habrá factura definitiva",
            confirmed_no_obligation=True,
            actor_user_id=actor.id,
        )
        assert created is True
        assert closure.docstatus == 0
        assert closure.created_by == actor.id
        snapshot = json.loads(closure.obligations_snapshot)
        assert snapshot["requires_confirmation"] is True
        assert [row["id"] for row in snapshot["draft_invoices"]] == [draft_invoice.id]
        assert database.session.execute(select(func.count(GLEntry.id))).scalar_one() == gl_before

        post_administrative_closure(closure, actor_user_id=actor.id)
        database.session.commit()

        assert closure.docstatus == 1
        assert closure.status == "closed"
        assert closure.approved_by == actor.id
        assert closure.company == "cacao"
        assert closure.reason == "No habrá factura definitiva"
        assert closure.confirmed_no_obligation is True
        assert len(json.loads(closure.closure_ids)) == 1
        charge_closures = (
            database.session.execute(select(ImportLandedCostChargeClosure).filter_by(charge_id=ids["charge_id"]))
            .scalars()
            .all()
        )
        assert len(charge_closures) == 1
        charge_closure = charge_closures[0]
        assert charge_closure.docstatus == 1
        assert charge_closure.invoiced_base_amount == Decimal("0")
        assert charge_closure.adjustment_base_amount == Decimal("-100")
        assert set(_net_by_book(charge_closure.id, ids["expense_account_id"]).values()) == {Decimal("-100")}
        assert set(_net_by_book(charge_closure.id, ids["pending_account_id"]).values()) == {Decimal("100")}
        assert _net_by_book(charge_closure.id, ids["inventory_account_id"]) == {}
        assert _pending_net(ids["pending_account_id"]) == Decimal("0")
        assert _stock_value(ids) == stock_before
        assert database.session.execute(select(StockLedgerEntry).filter_by(voucher_id=charge_closure.id)).scalars().all() == []
        assert database.session.get(PurchaseInvoice, draft_invoice.id).docstatus == 0
        assert database.session.execute(select(GLEntry).filter_by(voucher_id=draft_invoice.id)).scalars().all() == []

        gl_after = database.session.execute(select(func.count(GLEntry.id))).scalar_one()
        with pytest.raises(ValueError, match="ya está cerrado administrativamente"):
            prepare_administrative_closure(
                ids["landed_cost_id"],
                posting_date=CIERRE,
                reason="Reintento",
                confirmed_no_obligation=True,
                actor_user_id=actor.id,
            )
        database.session.rollback()
        assert database.session.execute(select(func.count(GLEntry.id))).scalar_one() == gl_after

        with pytest.raises(ValueError, match="cerrado administrativamente"):
            assert_shipment_allows_new_invoice(ids["landed_cost_id"])

        draft = database.session.get(PurchaseInvoice, draft_invoice.id)
        with audit_actor(actor.id, actor.name), approved_execution(draft, actor.id):
            with pytest.raises(PostingError, match="cerrado administrativamente"):
                submit_document(draft)
        database.session.rollback()
        assert database.session.get(PurchaseInvoice, draft_invoice.id).docstatus == 0


def test_cierre_administrativo_con_factura_resuelta_no_genera_ajuste(entorno_contable_aislado):
    """A shipment whose invoice equals the recognized cost closes without extra GL."""
    env = entorno_contable_aislado
    ids = _flujo_cierre_contabilizado(env, invoice_amount=Decimal("100"))
    with env.app.app_context():
        actor = database.session.get(User, ids["actor_id"])
        stock_before = _stock_value(ids)
        closure, created = prepare_administrative_closure(
            ids["landed_cost_id"],
            posting_date=CIERRE,
            reason="Expediente conciliado",
            confirmed_no_obligation=False,
            actor_user_id=actor.id,
        )
        assert created is True
        assert json.loads(closure.obligations_snapshot)["requires_confirmation"] is False
        post_administrative_closure(closure, actor_user_id=actor.id)
        database.session.commit()

        assert closure.docstatus == 1
        charge_closures = (
            database.session.execute(select(ImportLandedCostChargeClosure).filter_by(charge_id=ids["charge_id"]))
            .scalars()
            .all()
        )
        assert len(charge_closures) == 1
        assert charge_closures[0].adjustment_base_amount == Decimal("0")
        assert database.session.execute(select(GLEntry).filter_by(voucher_id=charge_closures[0].id)).scalars().all() == []
        assert _pending_net(ids["pending_account_id"]) == Decimal("0")
        assert _stock_value(ids) == stock_before


def test_cierre_administrativo_sin_factura_usa_cuenta_predeterminada_de_gasto(
    entorno_contable_aislado,
):
    """With no bill at all, explicit confirmation uses the existing default expense account."""
    env = entorno_contable_aislado
    ids = _flujo_cierre_contabilizado(env, post_invoice=False)
    with env.app.app_context():
        actor = database.session.get(User, ids["actor_id"])
        draft = database.session.get(PurchaseInvoice, ids["invoice_id"])
        draft.docstatus = 2
        database.session.commit()
        stock_before = _stock_value(ids)

        closure, _created = prepare_administrative_closure(
            ids["landed_cost_id"],
            posting_date=CIERRE,
            reason="No existe factura por esta importación",
            confirmed_no_obligation=True,
            actor_user_id=actor.id,
        )
        post_administrative_closure(closure, actor_user_id=actor.id)
        database.session.commit()

        charge_closure = database.session.execute(
            select(ImportLandedCostChargeClosure).filter_by(charge_id=ids["charge_id"])
        ).scalar_one()
        assert set(_net_by_book(charge_closure.id, ids["expense_account_id"]).values()) == {Decimal("-100")}
        assert _pending_net(ids["pending_account_id"]) == Decimal("0")
        assert _stock_value(ids) == stock_before


def test_cierre_administrativo_por_ui_audita_y_respeta_permisos(entorno_contable_aislado):
    """The detail page exposes the explicit action, audits it and rejects unauthorized users."""
    env = entorno_contable_aislado
    ids = _flujo_cierre_contabilizado(env, invoice_amount=Decimal("70"), post_invoice=False)
    with env.app.app_context():
        admin = database.session.get(User, ids["actor_id"])
        limited = _create_user_with_permissions(user_id="limited2772", role_name="cierre-admin-limitado", approve=False)
        draft_invoice = database.session.get(PurchaseInvoice, ids["invoice_id"])
        draft_no = draft_invoice.document_no or draft_invoice.id
        admin_client = _client_for(env, admin)
        limited_client = _client_for(env, limited)

    from flask import g

    page = admin_client.get(f"/buying/import-landed-cost/{ids['landed_cost_id']}")
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert "Cierre administrativo del expediente" in html
    assert "Cerrar administrativamente" in html
    assert "Facturas en borrador: 1" in html
    assert draft_no in html

    g.pop("_login_user", None)
    denied = limited_client.post(
        f"/buying/import-landed-cost/{ids['landed_cost_id']}/administrative-closure",
        data={
            "posting_date": CIERRE.isoformat(),
            "reason": "Intento sin permiso",
            "confirm_no_obligation": "1",
        },
    )
    assert denied.status_code == 403

    g.pop("_login_user", None)
    missing_confirmation = admin_client.post(
        f"/buying/import-landed-cost/{ids['landed_cost_id']}/administrative-closure",
        data={"posting_date": CIERRE.isoformat(), "reason": "Sin confirmación"},
        follow_redirects=True,
    )
    assert missing_confirmation.status_code == 200
    assert "confirme expresamente" in missing_confirmation.get_data(as_text=True)
    with env.app.app_context():
        assert database.session.execute(select(ImportLandedCostAdministrativeClosure)).scalars().all() == []

    g.pop("_login_user", None)
    response = admin_client.post(
        f"/buying/import-landed-cost/{ids['landed_cost_id']}/administrative-closure",
        data={
            "posting_date": CIERRE.isoformat(),
            "reason": "Confirmación de ausencia de factura del transportista",
            "confirm_no_obligation": "1",
        },
    )
    assert response.status_code == 302
    with env.app.app_context():
        closure = database.session.execute(select(ImportLandedCostAdministrativeClosure)).scalar_one()
        assert closure.docstatus == 1
        assert closure.created_by == admin.id
        assert closure.approved_by == admin.id
        assert closure.reason == "Confirmación de ausencia de factura del transportista"
        audit_rows = (
            database.session.execute(
                select(AuditTrail)
                .where(
                    AuditTrail.document_type == "import_landed_cost_administrative_closure",
                    AuditTrail.document_id == closure.id,
                )
                .order_by(AuditTrail.timestamp)
            )
            .scalars()
            .all()
        )
        assert {row.action for row in audit_rows} == {"created", "approved"}
        assert all(row.actor_name == admin.name for row in audit_rows)

    detail = admin_client.get(f"/buying/import-landed-cost/{ids['landed_cost_id']}")
    rendered = detail.get_data(as_text=True)
    assert "Expediente cerrado administrativamente el" in rendered
    assert "Confirmación de ausencia de factura del transportista" in rendered
    assert "Se confirmó expresamente que no habrá factura u obligación." in rendered
    assert "Cerrar administrativamente" not in rendered


def test_cierre_administrativo_cuatro_ojos_exige_aprobador_distinto(entorno_contable_aislado):
    """With the independent-approver policy the preparer cannot approve its own closure."""
    env = entorno_contable_aislado
    ids = _flujo_cierre_contabilizado(env, invoice_amount=Decimal("100"))
    with env.app.app_context():
        env.app.config["MODO_ESCRITORIO"] = False
        database.session.add(CacaoConfig(key="approval_require_different_approver_cacao", value="true"))
        admin = database.session.get(User, ids["actor_id"])
        approver = _create_user_with_permissions(user_id="approver2772", role_name="cierre-admin-aprobador", approve=True)
        admin_client = _client_for(env, admin)
        approver_client = _client_for(env, approver)

    response = admin_client.post(
        f"/buying/import-landed-cost/{ids['landed_cost_id']}/administrative-closure",
        data={"posting_date": CIERRE.isoformat(), "reason": "Cierre con aprobación independiente"},
    )
    assert response.status_code == 302
    with env.app.app_context():
        closure = database.session.execute(select(ImportLandedCostAdministrativeClosure)).scalar_one()
        assert closure.docstatus == 0
        assert closure.created_by == admin.id
        assert database.session.execute(select(GLEntry).filter_by(voucher_id=closure.id)).scalars().all() == []
        closure_id = closure.id

    from flask import g

    self_approval = admin_client.post(
        f"/buying/import-landed-cost/{ids['landed_cost_id']}/administrative-closure/{closure_id}/approve",
        follow_redirects=True,
    )
    assert self_approval.status_code == 200
    assert "usuario distinto" in self_approval.get_data(as_text=True)
    with env.app.app_context():
        assert database.session.get(ImportLandedCostAdministrativeClosure, closure_id).docstatus == 0

    g.pop("_login_user", None)
    approval = approver_client.post(
        f"/buying/import-landed-cost/{ids['landed_cost_id']}/administrative-closure/{closure_id}/approve",
        follow_redirects=True,
    )
    assert approval.status_code == 200
    assert "Cierre administrativo contabilizado correctamente." in approval.get_data(as_text=True)
    with env.app.app_context():
        saved = database.session.get(ImportLandedCostAdministrativeClosure, closure_id)
        assert saved.docstatus == 1
        assert saved.approved_by == approver.id
        audit_rows = (
            database.session.execute(
                select(AuditTrail)
                .where(
                    AuditTrail.document_type == "import_landed_cost_administrative_closure",
                    AuditTrail.document_id == closure_id,
                )
                .order_by(AuditTrail.timestamp)
            )
            .scalars()
            .all()
        )
        assert {row.action for row in audit_rows} == {"created", "approved"}
        actors_by_action = {row.action: row.actor_name for row in audit_rows}
        assert actors_by_action["created"] == admin.name
        assert actors_by_action["approved"] == approver.name
