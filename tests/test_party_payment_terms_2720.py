# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2720: catálogo de condiciones de pago y asignación a terceros.

El caso R2R-016 quedó bloqueado porque la tabla ``payment_terms`` no tenía
ruta de alta y el selector de la ficha del tercero solo ofrecía condiciones
existentes. Estas pruebas cubren el catálogo y la persistencia por compañía.
"""

from __future__ import annotations

import pytest
from werkzeug.datastructures import MultiDict

from cacao_accounting.database import (
    CompanyParty,
    Modules,
    Party,
    PaymentTerms,
    database,
)


def _party_id(code: str = "CLI001") -> str:
    """Devuelve el tercero sembrado en el entorno contable."""
    return str(database.session.execute(database.select(Party.id).filter_by(code=code)).scalar_one())


def _terms(name: str, *, active: bool = True, due_days: int = 30) -> PaymentTerms:
    """Crea una condición de pago del catálogo."""
    terms = PaymentTerms(name=name, due_days=due_days, is_active=active)
    database.session.add(terms)
    database.session.flush()
    return terms


def _row_values(payment_terms_id: str | None) -> MultiDict[str]:
    """Valores repetibles equivalentes al POST del formulario de tercero."""
    return MultiDict(
        {
            "company": ["cacao"],
            "company_is_active": ["1"],
            "receivable_account_id": [""],
            "payable_account_id": [""],
            "default_price_list_id": [""],
            "payment_terms_id": [payment_terms_id or ""],
        }
    )


def _company_party(party_id: str) -> CompanyParty:
    """Carga la configuración compartida del tercero en la compañía base."""
    return database.session.execute(database.select(CompanyParty).filter_by(party_id=party_id, company="cacao")).scalar_one()


@pytest.mark.parametrize(("code", "role"), [("CLI001", "customer"), ("PRV001", "supplier")])
def test_asigna_condiciones_de_pago_a_cliente_y_proveedor(entorno_contable_aislado, code, role):
    """La condición seleccionada se persiste en la fila compartida del tercero."""
    from cacao_accounting.party_settings import upsert_party_company_settings_rows

    with entorno_contable_aislado.app.app_context():
        terms = _terms(f"Net 30 {role}")
        party_id = _party_id(code)

        upsert_party_company_settings_rows(party_id, role, _row_values(terms.id))

        assert _company_party(party_id).payment_terms_id == terms.id


def test_rechaza_condiciones_inexistentes_o_inactivas(entorno_contable_aislado):
    """No se asigna una condición que no exista o esté deshabilitada."""
    from cacao_accounting.party_settings import upsert_party_company_settings_rows

    with entorno_contable_aislado.app.app_context():
        party_id = _party_id()
        inactive = _terms("Inactiva 2720", active=False)

        with pytest.raises(ValueError, match="no existen"):
            upsert_party_company_settings_rows(party_id, "customer", _row_values("missing-terms"))
        with pytest.raises(ValueError, match="no están activas"):
            upsert_party_company_settings_rows(party_id, "customer", _row_values(inactive.id))


def test_conserva_o_limpia_la_condicion_segun_el_formulario(entorno_contable_aislado):
    """Ausencia del campo conserva; envío vacío expresa la decisión de limpiar."""
    from cacao_accounting.party_settings import upsert_party_company_settings_rows

    with entorno_contable_aislado.app.app_context():
        terms = _terms("Net 15 conservar")
        party_id = _party_id()
        upsert_party_company_settings_rows(party_id, "customer", _row_values(terms.id))

        without_field = _row_values(terms.id)
        without_field.pop("payment_terms_id")
        upsert_party_company_settings_rows(party_id, "customer", without_field)
        assert _company_party(party_id).payment_terms_id == terms.id

        upsert_party_company_settings_rows(party_id, "customer", _row_values(None))
        assert _company_party(party_id).payment_terms_id is None


def test_catalogo_crea_edita_y_deshabilita(app, entorno_contable, authenticated_client):
    """La ruta administrativa mantiene el historial sin borrar condiciones."""
    del entorno_contable
    client = authenticated_client("admin")
    with app.app_context():
        module = database.session.execute(database.select(Modules).filter_by(module="admin")).scalar_one_or_none()
        previous = module.enabled if module else None
        if module is None:
            database.session.add(Modules(module="admin", default=False, enabled=True))
        else:
            module.enabled = True
        database.session.commit()
    try:
        assert client.get("/settings/payment-terms").status_code == 200
        created = client.post(
            "/settings/payment-terms",
            data={"name": "Net 45 UI", "due_days": "45", "is_active": "on"},
        )
        assert created.status_code == 302
        with app.app_context():
            terms = database.session.execute(database.select(PaymentTerms).filter_by(name="Net 45 UI")).scalar_one()
            terms_id = terms.id

        edited = client.post(
            "/settings/payment-terms",
            data={"terms_id": terms_id, "name": "Net 45 UI editada", "due_days": "50", "is_active": "on"},
        )
        assert edited.status_code == 302
        toggled = client.post("/settings/payment-terms", data={"terms_id": terms_id, "action": "toggle"})
        assert toggled.status_code == 302
        with app.app_context():
            terms = database.session.get(PaymentTerms, terms_id)
            assert terms.name == "Net 45 UI editada"
            assert terms.due_days == 50
            assert terms.is_active is False
    finally:
        with app.app_context():
            module = database.session.execute(database.select(Modules).filter_by(module="admin")).scalar_one()
            if previous is None:
                database.session.delete(module)
            else:
                module.enabled = previous
            database.session.commit()
