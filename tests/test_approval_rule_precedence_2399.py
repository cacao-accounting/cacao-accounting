# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2399: la especificidad de aprobación precede al rango monetario."""

from __future__ import annotations

from decimal import Decimal
from uuid import uuid4

from cacao_accounting.approval_engine import ApprovalEngine
from cacao_accounting.database import (
    ApprovalAction,
    ApprovalMatrix,
    ApprovalRequest,
    Roles,
    RolesAccess,
    RolesUser,
    SalesInvoice,
    User,
    UserCompanyAccess,
    database,
)
from cacao_accounting.database.helpers import obtener_id_modulo_por_nombre


def _usuario() -> User:
    """Crea un aprobador ordinario con permiso de venta mediante un rol."""
    sufijo = uuid4().hex[:8]
    usuario = User(
        id=f"u{sufijo}",
        user=f"aprobador_{sufijo}",
        name="Aprobador ordinario",
        password=b"x",
        classification="user",
        active=True,
        company="cacao",
    )
    database.session.add(usuario)
    database.session.flush()
    database.session.add(UserCompanyAccess(user_id=usuario.id, company_code="cacao"))
    rol = Roles(name=f"rol-{sufijo}", note="Aprobador de ventas")
    database.session.add(rol)
    database.session.flush()
    database.session.add(RolesUser(user_id=usuario.id, role_id=rol.id, active=True))
    modulo = obtener_id_modulo_por_nombre("sales")
    assert modulo is not None
    database.session.add(RolesAccess(rol_id=rol.id, module_id=modulo, access=True, view=True, approve=True))
    return usuario


def _regla(
    *,
    usuario: User | None = None,
    rol_id: str | None = None,
    maximo: Decimal,
    nivel: int = 1,
    minimo: Decimal = Decimal("0"),
) -> ApprovalMatrix:
    """Construye una regla de venta habilitada para el rango indicado."""
    regla = ApprovalMatrix(
        company_id="cacao",
        document_type="sales_invoice",
        user_id=usuario.id if usuario else None,
        role_id=rol_id,
        min_amount=minimo,
        max_amount=maximo,
        approval_level=nivel,
        enabled=True,
    )
    database.session.add(regla)
    database.session.flush()
    return regla


def _documento_con_solicitud(usuario: User, importe: str) -> tuple[SalesInvoice, ApprovalRequest]:
    """Prepara una factura y solicitud pendiente para evaluar can_approve."""
    solicitante = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
    documento = SalesInvoice(
        company="cacao",
        docstatus=0,
        transaction_currency="NIO",
        base_currency="NIO",
        grand_total=Decimal(importe),
        base_grand_total=Decimal(importe),
    )
    database.session.add(documento)
    database.session.flush()
    solicitud = ApprovalRequest(
        document_type="sales_invoice",
        document_id=documento.id,
        company_id="cacao",
        requested_by=solicitante.id,
        current_level=1,
        required_level=ApprovalEngine._get_required_level("cacao", "sales_invoice", Decimal(importe)),
        status="Pending Approval",
    )
    database.session.add(solicitud)
    database.session.flush()
    return documento, solicitud


def _rol_id(usuario: User) -> str:
    """Devuelve el rol concedido al aprobador ordinario."""
    return database.session.execute(database.select(RolesUser.role_id).filter_by(user_id=usuario.id, active=True)).scalar_one()


def test_regla_de_rol_fuera_de_rango_no_usa_cualquiera(entorno_contable_aislado):
    """Un rol específico fuera de rango bloquea aunque la regla global cubra el monto."""
    with entorno_contable_aislado.app.app_context():
        usuario = _usuario()
        rol = _regla(rol_id=_rol_id(usuario), maximo=Decimal("100"))
        _regla(maximo=Decimal("1000"))
        documento, solicitud = _documento_con_solicitud(usuario, "150")

        reglas = ApprovalEngine._get_user_rules(usuario.id, "cacao", "sales_invoice")

        assert reglas == [rol]
        assert ApprovalEngine._find_applicable_rule(reglas, Decimal("150"), usuario, 1) is None
        assert ApprovalEngine.can_approve(documento, usuario, req=solicitud) is False


def test_regla_de_usuario_fuera_de_rango_no_usa_rol_ni_cualquiera(entorno_contable_aislado):
    """La regla personal tiene precedencia absoluta sobre rol y regla global."""
    with entorno_contable_aislado.app.app_context():
        usuario = _usuario()
        personal = _regla(usuario=usuario, maximo=Decimal("100"))
        _regla(rol_id=_rol_id(usuario), maximo=Decimal("1000"))
        _regla(maximo=Decimal("1000"))
        documento, solicitud = _documento_con_solicitud(usuario, "150")

        reglas = ApprovalEngine._get_user_rules(usuario.id, "cacao", "sales_invoice")

        assert reglas == [personal]
        assert ApprovalEngine._find_applicable_rule(reglas, Decimal("150"), usuario, 1) is None
        assert ApprovalEngine.can_approve(documento, usuario, req=solicitud) is False


def test_cualquiera_aplica_si_no_hay_regla_de_usuario_ni_rol(entorno_contable_aislado):
    """Sin regla específica, la regla global puede autorizar con permisos de módulo."""
    with entorno_contable_aislado.app.app_context():
        usuario = _usuario()
        global_rule = _regla(maximo=Decimal("1000"))
        documento, solicitud = _documento_con_solicitud(usuario, "150")

        reglas = ApprovalEngine._get_user_rules(usuario.id, "cacao", "sales_invoice")

        assert reglas == [global_rule]
        assert ApprovalEngine.can_approve(documento, usuario, req=solicitud) is True


def test_regla_de_rol_dentro_de_rango_autoriza(entorno_contable_aislado):
    """Una regla específica que cubre el monto mantiene la autorización normal."""
    with entorno_contable_aislado.app.app_context():
        usuario = _usuario()
        rol = _regla(rol_id=_rol_id(usuario), maximo=Decimal("200"))
        _regla(maximo=Decimal("1000"))
        documento, solicitud = _documento_con_solicitud(usuario, "150")

        reglas = ApprovalEngine._get_user_rules(usuario.id, "cacao", "sales_invoice")

        assert reglas == [rol]
        assert ApprovalEngine.can_approve(documento, usuario, req=solicitud) is True


def test_ninguna_regla_cubre_el_importe_y_deniega(entorno_contable_aislado):
    """La ausencia total de cobertura mantiene la política fail-closed."""
    with entorno_contable_aislado.app.app_context():
        usuario = _usuario()
        _regla(rol_id=_rol_id(usuario), maximo=Decimal("100"))
        documento, solicitud = _documento_con_solicitud(usuario, "150")

        assert ApprovalEngine.can_approve(documento, usuario, req=solicitud) is False


def test_rangos_solapados_exigen_el_nivel_mas_alto(entorno_contable_aislado):
    """Una regla de nivel bajo no reduce el control cuando otra de mayor nivel cubre el monto."""
    with entorno_contable_aislado.app.app_context():
        aprobador_bajo = _usuario()
        _regla(usuario=aprobador_bajo, maximo=Decimal("5000"), nivel=1)
        _regla(maximo=Decimal("10000"), nivel=3)
        documento, solicitud = _documento_con_solicitud(aprobador_bajo, "2000")

        assert ApprovalEngine._get_required_level("cacao", "sales_invoice", Decimal("2000")) == 3
        assert ApprovalEngine.can_approve(documento, aprobador_bajo, req=solicitud) is False


def test_rechazo_registra_la_regla_que_cubre_el_monto(entorno_contable_aislado):
    """La evidencia del rechazo no atribuye un límite superior al importe rechazado."""
    with entorno_contable_aislado.app.app_context():
        aprobador = _usuario()
        regla_baja = _regla(usuario=aprobador, maximo=Decimal("99.99"), nivel=1)
        _regla(usuario=aprobador, minimo=Decimal("100"), maximo=Decimal("10000"), nivel=3)
        documento, solicitud = _documento_con_solicitud(aprobador, "10")

        ApprovalEngine.reject(documento, aprobador, comments="No aplica", request=solicitud)

        accion = database.session.execute(
            database.select(ApprovalAction).filter_by(approval_request_id=solicitud.id)
        ).scalar_one()
        assert accion.action == "reject"
        assert accion.document_amount == Decimal("10")
        assert accion.rule_id == regla_baja.id
        assert accion.level == 1
        assert accion.limit_allowed == Decimal("99.99")
