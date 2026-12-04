# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1982: la numeración bancaria rechaza referencias inactivas."""

from __future__ import annotations

from uuid import uuid4

from cacao_accounting.bancos.forms import FormularioCuentaBancaria
from cacao_accounting.database import Bank, BankAccount, Entity, ExternalCounter, database


def _referencias_de_alta() -> tuple[str, str, str]:
    """Crea el banco y la chequera seleccionables para el alta de cuenta."""
    suffix = uuid4().hex[:8]
    bank = Bank(name=f"Banco {suffix}", swift_code=f"BK{suffix}", is_active=True)
    counter = ExternalCounter(
        company="cacao",
        name=f"Chequera {suffix}",
        counter_type="checkbook",
        is_active=True,
    )
    database.session.add_all([bank, counter])
    database.session.flush()
    return str(bank.id), str(counter.id), suffix


def _datos_alta(bank_id: str, counter_id: str, suffix: str) -> dict[str, str]:
    """Construye datos válidos de cuenta salvo la referencia bajo prueba."""
    return {
        "bank_id": bank_id,
        "company": "cacao",
        "account_name": f"Cuenta {suffix}",
        "account_no": f"CTA-{suffix}",
        "currency": "NIO",
        "default_external_counter_id": counter_id,
    }


def test_chequera_que_se_desactiva_durante_el_alta_se_rechaza(app, entorno_contable, authenticated_client, monkeypatch):
    """El alta revalida una chequera desactivada tras validar el formulario."""
    with app.app_context():
        bank_id, counter_id, suffix = _referencias_de_alta()
        database.session.commit()

    validate = FormularioCuentaBancaria.validate_on_submit

    def validate_then_deactivate(form):
        valid = validate(form)
        if valid:
            counter = database.session.get(ExternalCounter, counter_id)
            assert counter is not None
            counter.is_active = False
            database.session.commit()
        return valid

    monkeypatch.setattr(FormularioCuentaBancaria, "validate_on_submit", validate_then_deactivate)
    response = authenticated_client("admin").post(
        "/cash_management/bank-account/new",
        data=_datos_alta(bank_id, counter_id, suffix),
    )

    assert response.status_code == 200
    assert "La chequera seleccionada no existe o está inactiva." in response.get_data(as_text=True)
    with app.app_context():
        assert database.session.execute(database.select(BankAccount)).scalars().all() == []


def test_chequera_que_cambia_de_compania_durante_el_alta_se_rechaza(app, entorno_contable, authenticated_client, monkeypatch):
    """El alta revalida la compañía de la chequera antes de persistir."""
    with app.app_context():
        bank_id, counter_id, suffix = _referencias_de_alta()
        foreign_company = f"OT{suffix}"
        database.session.add(
            Entity(
                code=foreign_company,
                name="Otra",
                company_name=f"Otra {suffix} SA",
                tax_id=f"J{suffix}",
                currency="NIO",
                enabled=True,
            )
        )
        database.session.commit()

    validate = FormularioCuentaBancaria.validate_on_submit

    def validate_then_change_company(form):
        valid = validate(form)
        if valid:
            counter = database.session.get(ExternalCounter, counter_id)
            assert counter is not None
            counter.company = foreign_company
            database.session.commit()
        return valid

    monkeypatch.setattr(FormularioCuentaBancaria, "validate_on_submit", validate_then_change_company)
    response = authenticated_client("admin").post(
        "/cash_management/bank-account/new",
        data=_datos_alta(bank_id, counter_id, suffix),
    )

    assert response.status_code == 200
    assert "La chequera no pertenece a la compañía indicada." in response.get_data(as_text=True)
    with app.app_context():
        assert database.session.execute(database.select(BankAccount)).scalars().all() == []


def test_chequera_activa_de_la_compania_se_guarda_como_predeterminada(app, entorno_contable, authenticated_client):
    """Una chequera vigente de la compañía queda vinculada a la cuenta creada."""
    with app.app_context():
        bank_id, counter_id, suffix = _referencias_de_alta()
        database.session.commit()

    response = authenticated_client("admin").post(
        "/cash_management/bank-account/new",
        data=_datos_alta(bank_id, counter_id, suffix),
    )

    assert response.status_code == 302
    with app.app_context():
        account = database.session.execute(database.select(BankAccount)).scalar_one()
        assert account.default_external_counter_id == counter_id
