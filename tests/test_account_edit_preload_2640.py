# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2640: editar una cuenta conserva clasificación, estado y condición de grupo.

``FormularioCuenta`` usa nombres de campo distintos a los atributos del modelo
(``clasificacion``/``classification``, ``activo``/``active``, ``grupo``/``group``),
así que ``obj=registro`` no los precargaba: guardar solo el nombre borraba la
clasificación y restablecía los checkboxes a sus valores por defecto.
"""

# pylint: disable=redefined-outer-name  # pytest inyecta fixtures como argumentos.

from __future__ import annotations

import re
from uuid import uuid4

import pytest

from cacao_accounting.database import Accounts, database


@pytest.fixture
def cuenta_contable(app):
    """Cuenta contable de cacao con clasificación y estado conocidos."""
    sufijo = uuid4().hex[:5]
    with app.app_context():
        cuenta = Accounts(
            entity="cacao",
            code=f"52.02.{sufijo}",
            name=f"Gasto QA {sufijo}",
            classification="gasto",
            account_type="expense",
            active=True,
            enabled=True,
            group=False,
        )
        database.session.add(cuenta)
        database.session.commit()
        datos = {"id": cuenta.id, "code": cuenta.code, "name": cuenta.name}
    yield datos
    with app.app_context():
        database.session.execute(database.delete(Accounts).where(Accounts.id == datos["id"]))
        database.session.commit()


def _opcion_seleccionada(html: str, campo: str) -> str | None:
    """Valor de la opción marcada como selected en un select nativo."""
    select = re.search(rf'<select[^>]*id="{campo}"[^>]*>([\s\S]*?)</select>', html)
    assert select, f"No se encontró el select {campo}"
    for etiqueta in re.findall(r"<option[^>]*>", select.group(1)):
        if "selected" in etiqueta:
            valor = re.search(r'value="([^"]*)"', etiqueta)
            return valor.group(1) if valor else None
    return None


def _checkbox_marcado(html: str, campo: str) -> bool:
    """Indica si el checkbox del campo se renderizó marcado."""
    etiqueta = re.search(rf'<input[^>]*id="{campo}"[^>]*>', html)
    assert etiqueta, f"No se encontró el checkbox {campo}"
    return "checked" in etiqueta.group(0)


def _guardar(cliente, cuenta: dict, html: str, nombre: str):
    """Reenvía el formulario como lo haría el navegador tras el GET."""
    return cliente.post(
        f"/accounting/account/{cuenta['id']}/edit",
        data={
            "code": cuenta["code"],
            "name": nombre,
            "entidad": "cacao",
            "clasificacion": _opcion_seleccionada(html, "clasificacion") or "",
            "account_type": _opcion_seleccionada(html, "account_type") or "",
            "currency": "",
            "padre": "",
            **({"activo": "y"} if _checkbox_marcado(html, "activo") else {}),
            **({"grupo": "y"} if _checkbox_marcado(html, "grupo") else {}),
        },
    )


def test_editar_cuenta_conserva_la_clasificacion(app, authenticated_client, cuenta_contable):
    """La clasificación vigente se muestra y sobrevive a guardar otro campo."""
    cliente = authenticated_client("admin")
    response = cliente.get(f"/accounting/account/{cuenta_contable['id']}/edit")

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert _opcion_seleccionada(html, "clasificacion") == "gasto"

    response = _guardar(cliente, cuenta_contable, html, "Gasto QA editado")

    assert response.status_code == 302
    with app.app_context():
        cuenta = database.session.get(Accounts, cuenta_contable["id"])
        assert cuenta.name == "Gasto QA editado"
        assert cuenta.classification == "gasto"
