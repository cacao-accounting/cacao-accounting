# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""CRUD del maestro de bancos: crear, leer, editar, habilitar y deshabilitar.

El formulario de alta y el de edición comparten plantilla, la edición exige
``cash.editar`` y el cambio de estado es una acción POST explícita. Un banco
inexistente responde 404 y un nombre vacío no persiste cambios.
"""

from __future__ import annotations

from uuid import uuid4

from cacao_accounting.database import Bank, database

BANK_LIST_PATH = "/cash_management/bank/list"
BANK_NEW_PATH = "/cash_management/bank/new"


def _crear_banco(sufijo: str, activo: bool = True) -> str:
    """Crea un banco directo en la base y devuelve su id."""
    banco = Bank(name=f"Banco CRUD {sufijo}", swift_code=f"SW{sufijo[:8].upper()}", is_active=activo)
    database.session.add(banco)
    database.session.commit()
    return str(banco.id)


def test_crear_banco_desde_formulario(app, authenticated_client):
    """El alta guarda nombre y SWIFT y vuelve al listado."""
    sufijo = uuid4().hex[:8]
    response = authenticated_client("admin").post(
        BANK_NEW_PATH,
        data={"name": f"Banco nuevo {sufijo}", "swift_code": "BACUNIXX"},
    )

    assert response.status_code == 302
    assert response.headers["Location"].endswith(BANK_LIST_PATH)
    with app.app_context():
        banco = database.session.query(Bank).filter_by(name=f"Banco nuevo {sufijo}").one()
        assert banco.swift_code == "BACUNIXX"
        assert banco.is_active is True


def test_formulario_rechaza_nombre_vacio(app, authenticated_client):
    """Un nombre vacío muestra el error y no crea filas."""
    with app.app_context():
        filas_antes = database.session.query(Bank).count()

    response = authenticated_client("admin").post(BANK_NEW_PATH, data={"name": "", "swift_code": ""})

    assert response.status_code == 200
    assert "Este campo es obligatorio." in response.get_data(as_text=True)
    with app.app_context():
        assert database.session.query(Bank).count() == filas_antes


def test_detalle_banco_muestra_datos_y_estado(app, authenticated_client):
    """La vista de lectura muestra nombre, SWIFT y el estado lógico."""
    sufijo = uuid4().hex[:8]
    with app.app_context():
        banco_id = _crear_banco(sufijo, activo=False)

    response = authenticated_client("admin").get(f"/cash_management/bank/{banco_id}")
    html = response.get_data(as_text=True)

    assert response.status_code == 200
    assert f"Banco CRUD {sufijo}" in html
    assert f"SW{sufijo[:8].upper()}" in html
    assert "Inactivo" in html


def test_editar_banco_carga_y_guarda_cambios(app, authenticated_client):
    """El formulario precarga el registro y persiste la edición."""
    sufijo = uuid4().hex[:8]
    with app.app_context():
        banco_id = _crear_banco(sufijo)

    formulario = authenticated_client("admin").get(f"/cash_management/bank/{banco_id}/edit")
    assert formulario.status_code == 200
    assert f"Banco CRUD {sufijo}" in formulario.get_data(as_text=True)

    response = authenticated_client("admin").post(
        f"/cash_management/bank/{banco_id}/edit",
        data={"name": f"Banco editado {sufijo}", "swift_code": "EDITADO1"},
    )

    assert response.status_code == 302
    assert response.headers["Location"].endswith(f"/cash_management/bank/{banco_id}")
    with app.app_context():
        banco = database.session.get(Bank, banco_id)
        assert banco.name == f"Banco editado {sufijo}"
        assert banco.swift_code == "EDITADO1"


def test_editar_banco_con_nombre_vacio_no_persiste(app, authenticated_client):
    """La validación del formulario conserva el nombre original."""
    sufijo = uuid4().hex[:8]
    with app.app_context():
        banco_id = _crear_banco(sufijo)

    response = authenticated_client("admin").post(
        f"/cash_management/bank/{banco_id}/edit",
        data={"name": "", "swift_code": "X"},
    )

    assert response.status_code == 200
    assert "Este campo es obligatorio." in response.get_data(as_text=True)
    with app.app_context():
        banco = database.session.get(Bank, banco_id)
        assert banco.name == f"Banco CRUD {sufijo}"


def test_deshabilitar_y_habilitar_banco(app, authenticated_client):
    """El cambio de estado es reversible y no altera los demás datos."""
    sufijo = uuid4().hex[:8]
    with app.app_context():
        banco_id = _crear_banco(sufijo, activo=True)

    response = authenticated_client("admin").post(f"/cash_management/bank/{banco_id}/toggle-active")
    assert response.status_code == 302
    with app.app_context():
        assert database.session.get(Bank, banco_id).is_active is False

    response = authenticated_client("admin").post(f"/cash_management/bank/{banco_id}/toggle-active")
    assert response.status_code == 302
    with app.app_context():
        banco = database.session.get(Bank, banco_id)
        assert banco.is_active is True
        assert banco.name == f"Banco CRUD {sufijo}"


def test_banco_inexistente_responde_404(authenticated_client):
    """Editar o cambiar estado de un banco inexistente no crea registros."""
    cliente = authenticated_client("admin")

    assert cliente.get("/cash_management/bank/no-existe/edit").status_code == 404
    assert cliente.post("/cash_management/bank/no-existe/toggle-active").status_code == 404


def test_editar_banco_requiere_permiso(app, authenticated_client):
    """Sin ``cash.editar`` la edición y el cambio de estado se rechazan."""
    sufijo = uuid4().hex[:8]
    with app.app_context():
        banco_id = _crear_banco(sufijo, activo=True)

    cliente = authenticated_client("reader")
    assert cliente.get(f"/cash_management/bank/{banco_id}/edit").status_code == 403
    assert cliente.post(f"/cash_management/bank/{banco_id}/toggle-active").status_code == 403
    with app.app_context():
        assert database.session.get(Bank, banco_id).is_active is True
