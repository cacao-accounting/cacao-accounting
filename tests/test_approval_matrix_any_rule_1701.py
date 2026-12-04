# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1701: la regla Cualquiera es elegible para aprobadores ordinarios."""

from __future__ import annotations

from decimal import Decimal
from uuid import uuid4

from cacao_accounting.approval_engine import ApprovalEngine
from cacao_accounting.database import (
    ApprovalRequest,
    ApprovalMatrix,
    CacaoConfig,
    Roles,
    RolesAccess,
    RolesUser,
    SalesInvoice,
    User,
    UserCompanyAccess,
    database,
)
from cacao_accounting.database.helpers import obtener_id_modulo_por_nombre


def _usuario_con_permiso_sales() -> User:
    """Create an ordinary user with sales approval permission."""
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
    rol = Roles(name=f"sales-approver-{sufijo}", note="Aprobador ordinario")
    database.session.add(rol)
    database.session.flush()
    database.session.add_all(
        [
            RolesUser(user_id=usuario.id, role_id=rol.id, active=True),
            UserCompanyAccess(user_id=usuario.id, company_code="cacao"),
            RolesAccess(
                rol_id=rol.id,
                module_id=obtener_id_modulo_por_nombre("sales"),
                access=True,
                view=True,
                approve=True,
                approval_rank=1,
            ),
            CacaoConfig(key="approval_engine_enabled_cacao", value="true"),
        ]
    )
    database.session.flush()
    return usuario


def test_regla_cualquiera_es_elegible_sin_regla_de_rol(entorno_contable_aislado):
    """A user with sales permission can approve through a global ANY rule."""
    with entorno_contable_aislado.app.app_context():
        usuario = _usuario_con_permiso_sales()
        invoice = SalesInvoice(company="cacao", document_type="sales_invoice", document_no="INV-ANY-1701", grand_total=100)
        database.session.add(invoice)
        database.session.flush()
        database.session.add(
            ApprovalMatrix(
                company_id="cacao",
                document_type="sales_invoice",
                user_id=None,
                role_id=None,
                min_amount=Decimal("0"),
                max_amount=None,
                approval_level=1,
                enabled=True,
            )
        )
        database.session.commit()

        assert ApprovalEngine.can_approve(invoice, usuario) is True


def test_regla_de_rol_tiene_prioridad_sobre_cualquiera(entorno_contable_aislado):
    """Si el usuario tiene rol con regla, no se mezcla la regla global."""
    with entorno_contable_aislado.app.app_context():
        usuario = _usuario_con_permiso_sales()
        role_id = database.session.execute(
            database.select(RolesUser.role_id).filter_by(user_id=usuario.id, active=True)
        ).scalar_one()
        invoice = SalesInvoice(company="cacao", document_type="sales_invoice", document_no="INV-ROLE-1701", grand_total=100)
        database.session.add(invoice)
        database.session.flush()
        database.session.add_all(
            [
                ApprovalMatrix(
                    company_id="cacao",
                    document_type="sales_invoice",
                    user_id=None,
                    role_id=role_id,
                    min_amount=Decimal("0"),
                    max_amount=None,
                    approval_level=1,
                    enabled=True,
                ),
                ApprovalMatrix(
                    company_id="cacao",
                    document_type="sales_invoice",
                    user_id=None,
                    role_id=None,
                    min_amount=Decimal("0"),
                    max_amount=None,
                    approval_level=3,
                    enabled=True,
                ),
            ]
        )
        request = ApprovalRequest(
            document_type="sales_invoice",
            document_id=invoice.id,
            company_id="cacao",
            requested_by=usuario.id,
            current_level=1,
            required_level=2,
            status="Pending Approval",
        )
        database.session.add(request)
        database.session.commit()

        assert ApprovalEngine.can_approve(invoice, usuario, req=request) is False
