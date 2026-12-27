# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Condiciones de pago por los canales de administración y Python."""

from decimal import Decimal
from uuid import uuid4

import pytest

from cacao_accounting.admin.payment_terms_service import save_payment_terms, toggle_payment_terms
from cacao_accounting.database import AuditTrail, PaymentTerms, User, database
from cacao_accounting.internal_control_service import audit_actor


def test_payment_terms_web_and_service_have_equivalent_state_and_audit(app, authenticated_client):
    """La misma condición conserva plazos y actor en ambos canales."""
    suffix = uuid4().hex[:8]
    fields = {"due_days": "30", "discount_days": "0", "discount_percent": "0", "is_active": "on"}
    response = authenticated_client("admin").post("/settings/payment-terms", data={**fields, "name": f"Web {suffix}"})
    assert response.status_code == 302
    with app.app_context():
        actor = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        web = database.session.execute(database.select(PaymentTerms).filter_by(name=f"Web {suffix}")).scalar_one()
        with audit_actor(str(actor.id), actor.name):
            internal = save_payment_terms({**fields, "name": f"Servicio {suffix}"})
            database.session.commit()
        for terms in (web, internal):
            assert (terms.due_days, terms.discount_days, terms.discount_percent, terms.is_active) == (
                30,
                0,
                Decimal("0"),
                True,
            )
            event = database.session.execute(
                database.select(AuditTrail).filter_by(document_type="payment_terms", document_id=terms.id, action="created")
            ).scalar_one()
            assert event.actor_user_id == actor.id


def test_payment_terms_partial_update_rejects_anonymous_and_preserves_zero_discount(app):
    """La edición parcial conserva ceros y rechaza escritores sin identidad."""
    with app.app_context():
        actor = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        with audit_actor(str(actor.id), actor.name):
            terms = save_payment_terms(
                {"name": f"Condición {uuid4().hex}", "due_days": "30", "discount_days": "0", "discount_percent": "0"}
            )
            database.session.commit()
        with audit_actor(None, "sin identidad"), pytest.raises(PermissionError):
            save_payment_terms({"name": "Sin permiso"}, terms=terms, partial=True)
        with audit_actor(str(actor.id), actor.name):
            save_payment_terms({"description": "Actualizada"}, terms=terms, partial=True)
            toggle_payment_terms(terms)
            database.session.commit()
        assert (terms.due_days, terms.discount_days, terms.discount_percent, terms.description) == (
            30,
            0,
            Decimal("0"),
            "Actualizada",
        )
        assert terms.is_active is True


def test_payment_terms_reject_invalid_discount_without_writes(app):
    """Porcentajes no finitos no dejan condiciones ni eventos persistidos."""
    name = f"Condición {uuid4().hex}"
    with app.app_context():
        actor = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        with audit_actor(str(actor.id), actor.name), pytest.raises(ValueError):
            save_payment_terms({"name": name, "discount_days": "0", "discount_percent": "NaN"})
        assert database.session.execute(database.select(PaymentTerms).filter_by(name=name)).first() is None
