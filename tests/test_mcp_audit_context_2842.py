# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Trazabilidad MCP: banderas de canal derivadas del contexto confiable (#2842).

Las banderas ``mcp_transaction`` / ``mcp_autoapprove`` nunca se leen del
payload del cliente; solo las fija el boundary MCP mediante gestores de
contexto y se restauran incluso ante excepciones. La acción web o aprobación
humana de un borrador MCP permanece en ``(False, False)``.
"""

from __future__ import annotations

import threading

import pytest

from cacao_accounting.audit_trail_service import (
    _MCP_CHANNEL,
    _log,
    current_mcp_flags,
    mcp_autoapproval_scope,
    mcp_operation_scope,
)


def test_banderas_por_defecto_son_accion_web():
    """Sin alcance MCP, el contexto es (False, False)."""
    assert current_mcp_flags() == (False, False)


def test_scope_operacion_marca_transaccion_sin_autoaprobar():
    """Un alta, edición, borrador o solicitud MCP es (True, False)."""
    with mcp_operation_scope():
        assert current_mcp_flags() == (True, False)
    assert current_mcp_flags() == (False, False)


def test_scope_autoaprobacion_marca_true_true_y_restaura():
    """La autoaprobación efectiva MCP es (True, True) y el alcance se limpia."""
    with mcp_autoapproval_scope():
        assert current_mcp_flags() == (True, True)
    assert current_mcp_flags() == (False, False)


def test_scope_se_restaura_incluso_ante_excepcion():
    """Un fallo dentro del alcance no deja el canal MCP contaminado."""
    with pytest.raises(RuntimeError, match="falla controlada"):
        with mcp_operation_scope():
            assert current_mcp_flags() == (True, False)
            raise RuntimeError("falla controlada")
    assert current_mcp_flags() == (False, False)


def test_nunca_se_permite_false_true():
    """El lector normaliza el estado inválido (False, True) a transacción MCP."""
    token = _MCP_CHANNEL.set((False, True))
    try:
        assert current_mcp_flags() == (True, True)
    finally:
        _MCP_CHANNEL.reset(token)


def test_contexto_aislado_entre_hilos():
    """El alcance MCP de un hilo no contamina el contexto del hilo principal."""
    observado: dict[str, tuple[bool, bool]] = {}

    def trabajador() -> None:
        with mcp_operation_scope():
            observado["dentro"] = current_mcp_flags()

    hilo = threading.Thread(target=trabajador)
    hilo.start()
    hilo.join()

    assert observado["dentro"] == (True, False)
    assert current_mcp_flags() == (False, False)


def test_log_deriva_banderas_del_contexto_y_ignora_el_documento(entorno_contable_aislado):
    """Los eventos persisten las banderas del contexto, no atributos inyectados."""
    from cacao_accounting.database import AuditTrail, User, database
    from cacao_accounting.internal_control_service import audit_actor

    app = entorno_contable_aislado.app

    with app.app_context():
        admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        admin_id = str(admin.id)
        with audit_actor(admin_id, "Admin Prueba"):
            assert current_mcp_flags() == (False, False)
            _log(
                "updated",
                {"id": "AUDCTX-WEB", "document_type": "user", "company": None},
                before={"v": 1},
                after={"v": 2},
                comment="web",
            )
            database.session.commit()

            with mcp_operation_scope():
                # El documento intenta inyectar un canal; el servicio debe ignorarlo.
                documento = {
                    "id": "AUDCTX-MCP",
                    "document_type": "user",
                    "company": None,
                    "mcp_autoapprove": True,
                    "_mcp_transaction": False,
                }
                _log(
                    "updated",
                    documento,
                    before={"v": 1},
                    after={"v": 3},
                    comment="mcp",
                )
                database.session.commit()

            with mcp_autoapproval_scope():
                _log(
                    "updated",
                    {"id": "AUDCTX-AUTO", "document_type": "user", "company": None},
                    before={"v": 3},
                    after={"v": 4},
                    comment="mcp-auto",
                )
                database.session.commit()

        web = database.session.execute(database.select(AuditTrail).where(AuditTrail.document_id == "AUDCTX-WEB")).scalar_one()
        mcp_row = database.session.execute(
            database.select(AuditTrail).where(AuditTrail.document_id == "AUDCTX-MCP")
        ).scalar_one()
        auto_row = database.session.execute(
            database.select(AuditTrail).where(AuditTrail.document_id == "AUDCTX-AUTO")
        ).scalar_one()

    assert (web.mcp_transaction, web.mcp_autoapprove) == (False, False)
    # La inyección en el documento no cambia la bandera: rige el contexto (True, False).
    assert (mcp_row.mcp_transaction, mcp_row.mcp_autoapprove) == (True, False)
    assert (auto_row.mcp_transaction, auto_row.mcp_autoapprove) == (True, True)


def test_solicitud_aprobacion_mcp_marca_contexto_durante_request_approval(app, monkeypatch):
    """La creacion de solicitud via MCP marca (True, False) tambien en request_approval (#2842).

    El hallazgo QA1 senalo que ApprovalEngine.request_approval se ejecutaba
    fuera del mcp_operation_scope, por lo que la evidencia primaria de la
    solicitud quedaba como accion web. Este test ancla que la mutacion de
    aprobacion observa el contexto MCP antes de confirmar.
    """
    from contextlib import nullcontext
    from types import SimpleNamespace

    from cacao_accounting.document_flow import mcp as mcp_flow

    observed = {}

    class FakeApprovalEngine:
        """Keep this test focused on the channel context around approval."""

        @staticmethod
        def is_enabled(_company):
            """Allow the test to reach the MCP request path."""
            return True

        @staticmethod
        def request_approval(_document, **_kwargs):
            """Capture the flags present when approval is requested."""
            observed["request_approval_flags"] = current_mcp_flags()
            return SimpleNamespace(id="APR-CTX", status="Pending Approval")

    user = SimpleNamespace(id="USER-1", is_authenticated=True, name="Requester")
    document = SimpleNamespace(id="DOC-1", company="cacao", docstatus=0)

    monkeypatch.setitem(app.config, "MODO_ESCRITORIO", False)
    monkeypatch.setattr("cacao_accounting.runtime_mode.is_desktop_mode", lambda: False)
    with app.app_context():
        monkeypatch.setattr(mcp_flow, "current_user", user)
        monkeypatch.setattr(
            mcp_flow, "get_document_type", lambda _: SimpleNamespace(module="sales", permission_module="sales")
        )
        monkeypatch.setattr(mcp_flow, "get_document_fresh", lambda *_: document)
        monkeypatch.setattr(mcp_flow, "document_matches_type", lambda *_: True)
        monkeypatch.setattr(mcp_flow, "exige_acceso_compania", lambda *args: None)
        monkeypatch.setattr("cacao_accounting.document_flow.lock_document_flow_document", lambda *_: None)
        monkeypatch.setattr("cacao_accounting.approval_engine.ApprovalEngine", FakeApprovalEngine)
        monkeypatch.setattr(mcp_flow, "audit_actor", lambda *_: nullcontext())
        monkeypatch.setattr(
            mcp_flow,
            "log_task_event",
            lambda *_args, **_kwargs: observed.setdefault("log_task_event_flags", current_mcp_flags()),
        )
        monkeypatch.setattr(mcp_flow.database.session, "commit", lambda: None)

        mcp_flow.request_document_approval_via_mcp(
            {"company_id": "cacao", "document_type": "sales_invoice", "document_id": "DOC-1"}
        )

    assert observed["request_approval_flags"] == (True, False)
    assert observed["log_task_event_flags"] == (True, False)
    assert current_mcp_flags() == (False, False)
