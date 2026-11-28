# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1701: la regla Cualquiera es elegible para aprobadores ordinarios."""

from __future__ import annotations

from decimal import Decimal
from uuid import uuid4

from cacao_accounting.approval_engine import ApprovalEngine
from cacao_accounting.database import (
    ApprovalMatrix,
    Roles,
    RolesAccess,
    RolesUser,
    User,
    database,
)
from cacao_accounting.database.helpers import obtener_id_modulo_por_nombre


def _usuario() -> User:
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
    return usuario


def test_regla_cualquiera_es_elegible_para_usuario_sin_rol(entorno_contable_aislado):
    """Una regla sin usuario ni rol debe aparecer en el selector del aprobador."""
    with entorno_contable_aislado.app.app_context():
        usuario = _usuario()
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

        reglas = ApprovalEngine._get_user_rules(usuario.id, "cacao", "sales_invoice")

        assert len(reglas) == 1
        assert reglas[0].user_id is None
        assert reglas[0].role_id is None
        assert ApprovalEngine._find_applicable_rule(reglas, Decimal("100"), usuario, 1) is not None


def test_regla_de_rol_tiene_prioridad_sobre_cualquiera(entorno_contable_aislado):
    """Si el usuario tiene rol con regla, no se mezcla la regla global."""
    with entorno_contable_aislado.app.app_context():
        usuario = _usuario()
        rol = Roles(name=f"rol-{uuid4().hex[:8]}", note="Aprobador")
        database.session.add(rol)
        database.session.flush()
        database.session.add(RolesUser(user_id=usuario.id, role_id=rol.id, active=True))
        modulo = obtener_id_modulo_por_nombre("sales")
        assert modulo is not None
        database.session.add(
            RolesAccess(
                rol_id=rol.id,
                module_id=modulo,
                access=True,
                view=True,
                approve=True,
            )
        )
        database.session.add_all(
            [
                ApprovalMatrix(
                    company_id="cacao",
                    document_type="sales_invoice",
                    user_id=None,
                    role_id=rol.id,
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
                    approval_level=1,
                    enabled=True,
                ),
            ]
        )
        database.session.commit()

        reglas = ApprovalEngine._get_user_rules(usuario.id, "cacao", "sales_invoice")

        assert len(reglas) == 1
        assert reglas[0].role_id == rol.id
