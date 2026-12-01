# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1567: el cambio de anticipos espera la misma aprobación que el matching."""

from __future__ import annotations

from types import SimpleNamespace

from cacao_accounting.compras.purchase_reconciliation_service import seed_matching_config_for_company
from cacao_accounting.control_review_service import _execute
from cacao_accounting.database import CompanyDefaultAccount, PurchaseMatchingConfig, database
from cacao_accounting.matching_config_service import update_matching_config


def _matching_values() -> dict:
    return {
        "matching_type": "2-way",
        "price_tolerance_type": "percentage",
        "price_tolerance_value": "1",
        "qty_tolerance_type": "percentage",
        "qty_tolerance_value": "1",
        "require_purchase_order": False,
        "bridge_account_required": False,
        "auto_reconcile": False,
        "allow_price_difference": False,
    }


def _seed() -> None:
    if (
        database.session.execute(database.select(PurchaseMatchingConfig).filter_by(company="cacao")).scalar_one_or_none()
        is None
    ):
        seed_matching_config_for_company("cacao")
    if (
        database.session.execute(database.select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one_or_none()
        is None
    ):
        database.session.add(CompanyDefaultAccount(company="cacao", apply_advances_automatically=False))
    database.session.commit()


def test_cambio_pendiente_no_aplica_anticipos(entorno_contable_aislado, monkeypatch):
    """Con revisión pendiente, el flag de anticipos permanece intacto."""
    app = entorno_contable_aislado.app
    with app.app_context():
        _seed()
        solicitud = SimpleNamespace(document_type="config_change")
        monkeypatch.setattr(
            "cacao_accounting.control_review_service.require_review",
            lambda *args, **kwargs: solicitud,
        )

        resultado = update_matching_config(
            "purchase",
            "cacao",
            _matching_values(),
            companion_changes={"apply_advances_automatically": True},
        )

        defaults = database.session.execute(database.select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
    assert resultado is solicitud
    assert defaults.apply_advances_automatically is False


def test_aprobacion_aplica_matching_y_anticipos(entorno_contable_aislado, monkeypatch):
    """Al ejecutar la revisión aprobada se aplican ambos cambios."""
    app = entorno_contable_aislado.app
    with app.app_context():
        _seed()
        monkeypatch.setattr(
            "cacao_accounting.control_review_service.require_review",
            lambda *args, **kwargs: None,
        )
        config = database.session.execute(database.select(PurchaseMatchingConfig).filter_by(company="cacao")).scalar_one()
        before = {
            field: getattr(config, field)
            for field in (
                "matching_type",
                "price_tolerance_type",
                "price_tolerance_value",
                "qty_tolerance_type",
                "qty_tolerance_value",
                "require_purchase_order",
                "bridge_account_required",
                "auto_reconcile",
                "allow_price_difference",
            )
        }
        after = _matching_values()
        request = SimpleNamespace(
            document_type="config_change",
            company_id="cacao",
            review_payload={
                "model": "purchase",
                "before": before,
                "after": after,
                "changed_fields": ["matching_type"],
                "companion_changes": {"apply_advances_automatically": True},
            },
        )

        _execute(request, SimpleNamespace(id="reviewer-1567"))

        config = database.session.execute(database.select(PurchaseMatchingConfig).filter_by(company="cacao")).scalar_one()
        defaults = database.session.execute(database.select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
    assert config.matching_type == "2-way"
    assert defaults.apply_advances_automatically is True
