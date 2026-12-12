# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Alcance por compañía de series de numeración y contadores externos.

#1828/#2198: en Cloud la clasificación o el rol administrativo no conceden
compañías implícitas. Un usuario con permiso contable pero sin concesión sobre
una compañía no puede leer ni modificar sus series de numeración ni sus
contadores externos, porque ambos afectan la numeración fiscal de esa compañía.
Las series globales (``company=None``) siguen siendo configuración del sistema.
"""

from __future__ import annotations

from uuid import uuid4

import pytest

from cacao_accounting.database import ExternalCounter, NamingSeries, database


@pytest.fixture
def escenario_configuracion(app, reference_users):
    """Series y contadores propios, ajenos y globales en modo Cloud."""
    app.config["MODO_ESCRITORIO"] = False
    sufijo = uuid4().hex[:8].upper()
    with app.app_context():
        serie_propia = NamingSeries(
            name=f"SERIE-PROPIA-{sufijo}",
            entity_type="sales_invoice",
            company="cacao",
            prefix_template=f"P-{sufijo}-",
            is_active=True,
            is_default=False,
        )
        serie_ajena = NamingSeries(
            name=f"SERIE-AJENA-{sufijo}",
            entity_type="sales_invoice",
            company="alpha",
            prefix_template=f"A-{sufijo}-",
            is_active=True,
            is_default=False,
        )
        serie_global = NamingSeries(
            name=f"SERIE-GLOBAL-{sufijo}",
            entity_type="purchase_invoice",
            company=None,
            prefix_template=f"G-{sufijo}-",
            is_active=True,
            is_default=False,
        )
        contador_propio = ExternalCounter(
            company="cacao",
            name=f"CONTADOR-PROPIO-{sufijo}",
            counter_type="checkbook",
            prefix="PROP-",
            last_used=0,
            is_active=True,
        )
        contador_ajeno = ExternalCounter(
            company="alpha",
            name=f"CONTADOR-AJENO-{sufijo}",
            counter_type="checkbook",
            prefix="AJEN-",
            last_used=7,
            is_active=True,
        )
        database.session.add_all([serie_propia, serie_ajena, serie_global, contador_propio, contador_ajeno])
        database.session.commit()
        return {
            "sufijo": sufijo,
            "serie_propia": serie_propia.id,
            "serie_ajena": serie_ajena.id,
            "serie_global": serie_global.id,
            "contador_propio": contador_propio.id,
            "contador_ajeno": contador_ajeno.id,
        }


def _serie(app, serie_id: str) -> NamingSeries:
    with app.app_context():
        return database.session.get(NamingSeries, serie_id)


def _contador(app, contador_id: str) -> ExternalCounter:
    with app.app_context():
        return database.session.get(ExternalCounter, contador_id)


def _datos_serie(nombre: str, company: str = "") -> dict[str, str]:
    return {
        "nombre": nombre,
        "entity_type": "sales_invoice",
        "company": company,
        "prefix_template": "X-",
        "current_value": "0",
        "increment": "1",
        "padding": "5",
        "reset_policy": "never",
        "is_active": "y",
    }


def _datos_contador(nombre: str, company: str) -> dict[str, str]:
    return {
        "company": company,
        "nombre": nombre,
        "counter_type": "checkbook",
        "prefix": "X-",
        "padding": "5",
        "is_active": "y",
        "description": "",
        "naming_series_id": "",
    }


def test_listado_de_series_solo_muestra_companias_autorizadas(escenario_configuracion, authenticated_client):
    """El listado muestra las series propias y globales, nunca las ajenas."""
    client = authenticated_client("admin")
    datos = escenario_configuracion

    response = client.get("/accounting/naming-series/list")

    assert response.status_code == 200
    cuerpo = response.get_data(as_text=True)
    assert f"SERIE-PROPIA-{datos['sufijo']}" in cuerpo
    assert f"SERIE-GLOBAL-{datos['sufijo']}" in cuerpo
    assert f"SERIE-AJENA-{datos['sufijo']}" not in cuerpo


def test_listado_de_series_rechaza_filtro_de_compania_ajena(escenario_configuracion, authenticated_client):
    """Filtrar el listado por una compañía no concedida se rechaza."""
    client = authenticated_client("admin")

    response = client.get("/accounting/naming-series/list?company=alpha")

    assert response.status_code == 403


@pytest.mark.parametrize("metodo", ["get", "post"])
def test_editar_serie_ajena_deniega(escenario_configuracion, authenticated_client, metodo):
    """No se puede abrir ni guardar la edición de una serie de otra compañía."""
    client = authenticated_client("admin")
    serie_id = escenario_configuracion["serie_ajena"]

    respuesta = getattr(client, metodo)(
        f"/accounting/naming-series/{serie_id}/edit",
        data=_datos_serie("SERIE-SECUESTRADA", company="alpha"),
    )

    assert respuesta.status_code == 403
    if metodo == "post":
        assert _serie(client.application, serie_id).name != "SERIE-SECUESTRADA"


def test_operaciones_sobre_serie_ajena_deniegan(escenario_configuracion, authenticated_client):
    """Activar, predeterminar o eliminar una serie ajena se rechaza."""
    client = authenticated_client("admin")
    datos = escenario_configuracion
    serie_id = datos["serie_ajena"]

    assert client.post(f"/accounting/naming-series/{serie_id}/toggle-active").status_code == 403
    assert client.post(f"/accounting/naming-series/{serie_id}/toggle-default").status_code == 403
    assert client.post(f"/accounting/naming-series/{serie_id}/delete").status_code == 403

    serie = _serie(client.application, serie_id)
    assert serie is not None
    assert serie.is_active is True
    assert serie.is_default is False


def test_crear_serie_para_compania_ajena_deniega(escenario_configuracion, authenticated_client):
    """El formulario no permite crear una serie en una compañía no concedida."""
    client = authenticated_client("admin")
    nombre = f"SERIE-INTRUSA-{escenario_configuracion['sufijo']}"

    response = client.post("/accounting/naming-series/new", data=_datos_serie(nombre, company="alpha"))

    assert response.status_code in {200, 400, 403}
    with client.application.app_context():
        assert database.session.execute(database.select(NamingSeries).filter_by(name=nombre)).scalar_one_or_none() is None


def test_crear_serie_propia_y_global_se_permite(escenario_configuracion, authenticated_client):
    """La serie de una compañía concedida y la global siguen siendo configurables."""
    client = authenticated_client("admin")
    sufijo = escenario_configuracion["sufijo"]
    propia = f"SERIE-NUEVA-PROPIA-{sufijo}"
    global_ = f"SERIE-NUEVA-GLOBAL-{sufijo}"

    assert client.post("/accounting/naming-series/new", data=_datos_serie(propia, company="cacao")).status_code in {
        301,
        302,
        303,
    }
    assert client.post("/accounting/naming-series/new", data=_datos_serie(global_)).status_code in {
        301,
        302,
        303,
    }
    with client.application.app_context():
        assert database.session.execute(database.select(NamingSeries).filter_by(name=propia)).scalar_one()
        assert database.session.execute(database.select(NamingSeries).filter_by(name=global_)).scalar_one()


def test_listado_de_contadores_solo_muestra_companias_autorizadas(escenario_configuracion, authenticated_client):
    """El listado de contadores oculta los de compañías no concedidas."""
    client = authenticated_client("admin")
    datos = escenario_configuracion

    response = client.get("/accounting/external-counter/list")

    assert response.status_code == 200
    cuerpo = response.get_data(as_text=True)
    assert f"CONTADOR-PROPIO-{datos['sufijo']}" in cuerpo
    assert f"CONTADOR-AJENO-{datos['sufijo']}" not in cuerpo
    assert client.get("/accounting/external-counter/list?company=alpha").status_code == 403


@pytest.mark.parametrize("metodo", ["get", "post"])
def test_editar_contador_ajeno_deniega(escenario_configuracion, authenticated_client, metodo):
    """No se puede abrir ni guardar la edición de un contador ajeno."""
    client = authenticated_client("admin")
    contador_id = escenario_configuracion["contador_ajeno"]

    respuesta = getattr(client, metodo)(
        f"/accounting/external-counter/{contador_id}/edit",
        data=_datos_contador("CONTADOR-SECUESTRADO", company="alpha"),
    )

    assert respuesta.status_code == 403
    if metodo == "post":
        assert _contador(client.application, contador_id).name != "CONTADOR-SECUESTRADO"


def test_operaciones_sobre_contador_ajeno_deniegan(escenario_configuracion, authenticated_client):
    """Ajustar, activar o auditar un contador ajeno se rechaza."""
    client = authenticated_client("admin")
    contador_id = escenario_configuracion["contador_ajeno"]

    assert client.get(f"/accounting/external-counter/{contador_id}/audit-log").status_code == 403
    assert client.post(f"/accounting/external-counter/{contador_id}/toggle-active").status_code == 403
    assert (
        client.post(
            f"/accounting/external-counter/{contador_id}/adjust",
            data={"new_last_used": "999", "reason": "Ajuste intruso"},
        ).status_code
        == 403
    )

    contador = _contador(client.application, contador_id)
    assert contador.is_active is True
    assert contador.last_used == 7


def test_crear_contador_para_compania_ajena_deniega(escenario_configuracion, authenticated_client):
    """El formulario no permite crear un contador en una compañía no concedida."""
    client = authenticated_client("admin")
    nombre = f"CONTADOR-INTRUSO-{escenario_configuracion['sufijo']}"

    response = client.post("/accounting/external-counter/new", data=_datos_contador(nombre, company="alpha"))

    assert response.status_code in {200, 400, 403}
    with client.application.app_context():
        assert database.session.execute(database.select(ExternalCounter).filter_by(name=nombre)).scalar_one_or_none() is None


def test_contador_propio_sigue_siendo_configurable(escenario_configuracion, authenticated_client):
    """Un contador de una compañía concedida se puede editar y activar."""
    client = authenticated_client("admin")
    contador_id = escenario_configuracion["contador_propio"]

    assert client.get(f"/accounting/external-counter/{contador_id}/edit").status_code == 200
    assert client.post(f"/accounting/external-counter/{contador_id}/toggle-active").status_code in {301, 302, 303}
    assert _contador(client.application, contador_id).is_active is False


def test_listado_anios_fiscales_solo_muestra_companias_autorizadas(escenario_configuracion, authenticated_client):
    """El listado de años fiscales no expone los de compañías no concedidas."""
    from datetime import date

    from cacao_accounting.database import FiscalYear

    client = authenticated_client("admin")
    sufijo = escenario_configuracion["sufijo"]
    with client.application.app_context():
        database.session.add_all(
            [
                FiscalYear(
                    entity="cacao",
                    name=f"FY-PROPIO-{sufijo}",
                    year_start_date=date(2026, 1, 1),
                    year_end_date=date(2026, 12, 31),
                ),
                FiscalYear(
                    entity="alpha",
                    name=f"FY-AJENO-{sufijo}",
                    year_start_date=date(2026, 1, 1),
                    year_end_date=date(2026, 12, 31),
                ),
            ]
        )
        database.session.commit()

    response = client.get("/accounting/fiscal_year/list")

    assert response.status_code == 200
    cuerpo = response.get_data(as_text=True)
    assert f"FY-PROPIO-{sufijo}" in cuerpo
    assert f"FY-AJENO-{sufijo}" not in cuerpo


def test_listado_comprobantes_solo_muestra_companias_autorizadas(escenario_configuracion, authenticated_client):
    """El listado de comprobantes no expone los de compañías no concedidas."""
    from datetime import date

    from cacao_accounting.database import ComprobanteContable

    client = authenticated_client("admin")
    sufijo = escenario_configuracion["sufijo"]
    with client.application.app_context():
        database.session.add_all(
            [
                ComprobanteContable(
                    entity="cacao",
                    date=date(2026, 5, 10),
                    memo=f"COMP-PROPIO-{sufijo}",
                    document_no=f"CP-{sufijo}",
                ),
                ComprobanteContable(
                    entity="alpha",
                    date=date(2026, 5, 10),
                    memo=f"COMP-AJENO-{sufijo}",
                    document_no=f"CA-{sufijo}",
                ),
            ]
        )
        database.session.commit()

    response = client.get("/accounting/journal/list")

    assert response.status_code == 200
    cuerpo = response.get_data(as_text=True)
    assert f"CP-{sufijo}" in cuerpo
    assert f"CA-{sufijo}" not in cuerpo


def test_listado_revalorizaciones_solo_muestra_companias_autorizadas(escenario_configuracion, authenticated_client):
    """El listado de revalorizaciones no expone las de compañías no concedidas."""
    from datetime import date

    from cacao_accounting.database import ExchangeRevaluation

    client = authenticated_client("admin")
    sufijo = escenario_configuracion["sufijo"]
    with client.application.app_context():
        database.session.add_all(
            [
                ExchangeRevaluation(
                    company="cacao",
                    posting_date=date(2026, 5, 31),
                    run_date=date(2026, 5, 31),
                    year=2026,
                    month=5,
                    status="posted",
                    docstatus=1,
                    document_no=f"REV-PROPIA-{sufijo}",
                ),
                ExchangeRevaluation(
                    company="alpha",
                    posting_date=date(2026, 5, 31),
                    run_date=date(2026, 5, 31),
                    year=2026,
                    month=5,
                    status="posted",
                    docstatus=1,
                    document_no=f"REV-AJENA-{sufijo}",
                ),
            ]
        )
        database.session.commit()

    response = client.get("/accounting/exchange-revaluation")

    assert response.status_code == 200
    cuerpo = response.get_data(as_text=True)
    assert f"REV-PROPIA-{sufijo}" in cuerpo
    assert f"REV-AJENA-{sufijo}" not in cuerpo


def _cliente_contable(app, sufijo: str):
    """Crea un usuario no administrador con crear/editar contable en cacao."""
    from cacao_accounting.database import Modules, Roles, RolesAccess, RolesUser, User, UserCompanyAccess

    with app.app_context():
        module_id = database.session.execute(database.select(Modules.id).filter_by(module="accounting")).scalar_one()
        role = Roles(name=f"cfg-{sufijo}", note="Configuración contable")
        user = User(
            id=f"cfg-{sufijo}",
            user=f"cfg_{sufijo}",
            name="Configuración",
            password=b"unused",
            active=True,
            company="cacao",
        )
        database.session.add_all([role, user])
        database.session.flush()
        database.session.add_all(
            [
                RolesAccess(rol_id=role.id, module_id=module_id, access=True, view=True, create=True, edit=True),
                RolesUser(user_id=user.id, role_id=role.id, active=True),
                UserCompanyAccess(user_id=user.id, company_code="cacao"),
            ]
        )
        database.session.commit()
        return user.id, user.auth_version


def _entidad_ajena(app, sufijo: str):
    """Crea una compañía sin conceder al usuario de prueba."""
    from cacao_accounting.database import Entity

    with app.app_context():
        code = f"z{sufijo[:6]}"
        entity = Entity(
            code=code,
            name=f"Compañía ajena {sufijo}",
            company_name=f"Compañía ajena {sufijo} SA",
            tax_id=f"J-{sufijo}",
            currency="NIO",
            enabled=True,
            status="activo",
        )
        database.session.add(entity)
        database.session.commit()
        return code, entity.id


def test_listado_entidades_solo_muestra_companias_autorizadas(escenario_configuracion, authenticated_client):
    """El listado de entidades no expone compañías sin concesión."""
    client = authenticated_client("admin")
    sufijo = escenario_configuracion["sufijo"]
    code, _ = _entidad_ajena(client.application, f"A{sufijo}")

    response = client.get("/accounting/entity/list")

    assert response.status_code == 200
    cuerpo = response.get_data(as_text=True)
    assert f"Compañía ajena A{sufijo} SA" not in cuerpo
    assert code not in cuerpo


def test_detalle_entidad_ajena_deniega(escenario_configuracion, authenticated_client):
    """Ver el detalle de una compañía sin concesión responde 403."""
    client = authenticated_client("admin")
    code, _ = _entidad_ajena(client.application, f"B{escenario_configuracion['sufijo']}")

    assert client.get(f"/accounting/entity/{code}").status_code == 403


def test_editar_entidad_ajena_deniega(escenario_configuracion, authenticated_client):
    """Ni la lectura ni el POST de edición de una compañía ajena son accesibles."""
    client = authenticated_client("admin")
    sufijo = escenario_configuracion["sufijo"]
    code, _ = _entidad_ajena(client.application, f"C{sufijo}")

    assert client.get(f"/accounting/entity/edit/{code}").status_code == 403
    response = client.post(
        f"/accounting/entity/edit/{code}",
        data={"id_fiscal": "J-INTRUSO", "razon_social": "Secuestrada", "nombre_comercial": "Secuestrada"},
    )
    assert response.status_code == 403
    with client.application.app_context():
        from cacao_accounting.database import Entity

        entidad = database.session.execute(database.select(Entity).filter_by(code=code)).scalar_one()
        assert entidad.company_name == f"Compañía ajena C{sufijo} SA"
        assert entidad.tax_id != "J-INTRUSO"


def test_activar_e_inactivar_entidad_ajena_deniegan(escenario_configuracion, authenticated_client):
    """Las transiciones de estado de una compañía ajena se rechazan."""
    from cacao_accounting.database import Entity

    client = authenticated_client("admin")
    sufijo = escenario_configuracion["sufijo"]
    code, entity_id = _entidad_ajena(client.application, f"D{sufijo}")

    assert client.get(f"/accounting/entity/set_inactive/{entity_id}").status_code == 403
    with client.application.app_context():
        assert database.session.execute(database.select(Entity.enabled).filter_by(code=code)).scalar_one() is True

    with client.application.app_context():
        entidad = database.session.execute(database.select(Entity).filter_by(code=code)).scalar_one()
        entidad.enabled = False
        entidad.status = "inactivo"
        database.session.commit()

    assert client.get(f"/accounting/entity/set_active/{entity_id}").status_code == 403
    with client.application.app_context():
        assert database.session.execute(database.select(Entity.enabled).filter_by(code=code)).scalar_one() is False


def test_eliminar_entidad_ajena_deniega(escenario_configuracion, authenticated_client):
    """Eliminar una compañía sin concesión responde 403 y no borra el registro."""
    from cacao_accounting.database import Entity

    client = authenticated_client("admin")
    code, entity_id = _entidad_ajena(client.application, f"E{escenario_configuracion['sufijo']}")

    assert client.post(f"/accounting/entity/delete/{entity_id}").status_code == 403
    with client.application.app_context():
        assert database.session.execute(database.select(Entity.id).filter_by(code=code)).scalar_one_or_none() is not None


def test_crear_entidad_y_global_requieren_administrador(escenario_configuracion, app):
    """En Cloud, crear compañías o series globales es administración del sistema."""
    sufijo = escenario_configuracion["sufijo"]
    user_id, auth_version = _cliente_contable(app, sufijo)
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = user_id
        session["_auth_version"] = auth_version
        session["_fresh"] = True

    codigo = f"y{sufijo[:6]}"
    respuesta_entidad = client.post(
        "/accounting/entity/new",
        data={
            "id": codigo,
            "razon_social": "Compañía intrusa SA",
            "nombre_comercial": "Intrusa",
            "id_fiscal": f"J-{sufijo}",
            "moneda": "NIO",
        },
    )
    assert respuesta_entidad.status_code == 403

    respuesta_global = client.post("/accounting/naming-series/new", data=_datos_serie(f"GLOBAL-{sufijo}"))
    assert respuesta_global.status_code == 403

    respuesta_propia = client.post("/accounting/naming-series/new", data=_datos_serie(f"PROPIA-{sufijo}", company="cacao"))
    assert respuesta_propia.status_code in {301, 302, 303}

    with app.app_context():
        from cacao_accounting.database import Entity, NamingSeries

        assert database.session.execute(database.select(Entity.id).filter_by(code=codigo)).scalar_one_or_none() is None
        assert (
            database.session.execute(database.select(NamingSeries.id).filter_by(name=f"GLOBAL-{sufijo}")).scalar_one_or_none()
            is None
        )
        assert (
            database.session.execute(database.select(NamingSeries.id).filter_by(name=f"PROPIA-{sufijo}")).scalar_one_or_none()
            is not None
        )


def test_predeterminar_entidad_requiere_administrador_en_cloud(escenario_configuracion, app):
    """Un usuario contable no administrador no cambia la compañía predeterminada global."""
    sufijo = escenario_configuracion["sufijo"]
    user_id, auth_version = _cliente_contable(app, f"P{sufijo}")
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = user_id
        session["_auth_version"] = auth_version
        session["_fresh"] = True

    with app.app_context():
        from cacao_accounting.database import Entity

        entity_id = database.session.execute(database.select(Entity.id).filter_by(code="cacao")).scalar_one()
        antes = database.session.execute(database.select(Entity.default, Entity.status).filter_by(code="cacao")).one()

    assert client.get(f"/accounting/entity/set_default/{entity_id}").status_code == 403

    with app.app_context():
        from cacao_accounting.database import Entity

        despues = database.session.execute(database.select(Entity.default, Entity.status).filter_by(code="cacao")).one()
        assert despues == antes


def test_serie_inexistente_retorna_404_sin_acceder_a_sus_atributos(app):
    """Una serie ausente detiene el flujo antes de consultar su compañía."""
    from werkzeug.exceptions import NotFound
    from cacao_accounting.contabilidad.routes import _enforce_counter_series_scope

    with app.test_request_context():
        with pytest.raises(NotFound):
            _enforce_counter_series_scope(f"missing-{uuid4().hex}", "cacao")
