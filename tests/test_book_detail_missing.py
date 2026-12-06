# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#1787: el detalle de libro responde 404 para un código inexistente."""

from __future__ import annotations

from uuid import uuid4

from cacao_accounting.database import Book, database


def test_libro_inexistente_responde_404(app, authenticated_client, entorno_contable):
    """Un código que no existe no produce 500."""
    del entorno_contable

    response = authenticated_client("admin").get("/accounting/book/NO-EXISTE")

    assert response.status_code == 404


def test_libro_existente_renderiza_el_codigo(app, authenticated_client, entorno_contable):
    """El control positivo sigue mostrando el libro."""
    del entorno_contable

    response = authenticated_client("admin").get("/accounting/book/DEFAULT_BOOK")

    assert response.status_code == 200
    assert "DEFAULT_BOOK" in response.get_data(as_text=True)


def _crear_libro_alpha(app) -> tuple[str, str]:
    """Crea un libro de Alpha que no debe aparecer a usuarios solo de cacao."""
    codigo = f"AL{uuid4().hex[:8]}"
    nombre = f"Libro confidencial {codigo}"
    with app.app_context():
        database.session.add(Book(code=codigo, name=nombre, entity="alpha", currency="USD", status="activo", is_primary=False))
        database.session.commit()
    return codigo, nombre


def test_detalle_de_libro_de_otra_compania_se_deniega_en_cloud(app, authenticated_client, monkeypatch):
    """Un usuario autorizado solo para cacao no puede consultar libros Alpha."""
    monkeypatch.setitem(app.config, "MODO_ESCRITORIO", False)
    codigo, nombre = _crear_libro_alpha(app)

    response = authenticated_client("admin").get(f"/accounting/book/{codigo}")

    assert response.status_code == 403
    assert codigo not in response.get_data(as_text=True)
    assert nombre not in response.get_data(as_text=True)


def test_listado_de_libros_oculta_companias_sin_acceso_en_cloud(app, authenticated_client, monkeypatch):
    """El listado expone libros solo de las compañías concedidas al usuario."""
    monkeypatch.setitem(app.config, "MODO_ESCRITORIO", False)
    codigo, nombre = _crear_libro_alpha(app)

    response = authenticated_client("admin").get("/accounting/book/list")
    contenido = response.get_data(as_text=True)

    assert response.status_code == 200
    assert "DEFAULT_BOOK" in contenido
    assert codigo not in contenido
    assert nombre not in contenido
