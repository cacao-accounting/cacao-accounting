# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1787: predeterminar una entidad inexistente responde 404 sin mutar nada."""

from __future__ import annotations

from uuid import uuid4


def test_set_default_inexistente_responde_404(app, entorno_contable, authenticated_client):
    """Un ID desconocido no produce 500 ni cambia la entidad predeterminada."""
    from cacao_accounting.database import Entity, database

    with app.app_context():
        antes = (
            database.session.execute(database.select(Entity.code).filter_by(default=True).order_by(Entity.code))
            .scalars()
            .all()
        )

    response = authenticated_client("admin").get("/accounting/entity/set_default/ENTIDAD-QUE-NO-EXISTE")

    assert response.status_code == 404
    with app.app_context():
        despues = (
            database.session.execute(database.select(Entity.code).filter_by(default=True).order_by(Entity.code))
            .scalars()
            .all()
        )
        assert despues == antes


def test_editar_entidad_inexistente_responde_404(app, entorno_contable, authenticated_client):
    """La ruta de edición incluida en el alcance no responde 500."""
    response = authenticated_client("admin").get("/accounting/entity/edit/ENTIDAD-QUE-NO-EXISTE")

    assert response.status_code == 404


def test_set_default_alinea_indicadores_y_lectores(app, entorno_contable, authenticated_client):
    """#1770: la nueva predeterminada también gobierna los lectores por status."""
    from cacao_accounting.contabilidad.auxiliares import obtener_entidad
    from cacao_accounting.database import Entity, database

    sufijo = uuid4().hex[:8].upper()
    with app.app_context():
        anterior = database.session.execute(database.select(Entity).filter_by(code="cacao")).scalar_one()
        anterior.default = True
        anterior.status = "default"
        nueva = Entity(
            code=f"B{sufijo}",
            name=f"Compañía {sufijo}",
            company_name=f"Compañía {sufijo} SA",
            tax_id=f"J{sufijo}",
            currency="NIO",
            enabled=True,
            status="activo",
            default=False,
        )
        database.session.add(nueva)
        database.session.commit()
        anterior_id = anterior.id
        nueva_id = nueva.id

    response = authenticated_client("admin").get(f"/accounting/entity/set_default/{nueva_id}")

    assert response.status_code == 302
    with app.app_context():
        database.session.expire_all()
        nueva = database.session.get(Entity, nueva_id)
        anterior = database.session.get(Entity, anterior_id)
        assert nueva is not None and anterior is not None
        assert nueva.default is True
        assert nueva.status == "default"
        assert anterior.default is False
        assert anterior.status == "activo"

        leida = obtener_entidad()
        assert leida is not None
        assert leida[0].id == nueva_id

        por_bandera = database.session.execute(database.select(Entity.code).filter_by(default=True)).scalars().all()
        por_estado = database.session.execute(database.select(Entity.code).filter_by(status="default")).scalars().all()
        assert por_bandera == por_estado == [nueva.code]
