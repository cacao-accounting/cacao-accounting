# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2602: el core no depende de Bancos y usa registros de extension.

Los modulos transversales (posting, aprobacion y revision de controles) deben
consumir contratos de dominio o registros, nunca helpers privados de bancos.
"""

from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace

import pytest

CORE_MODULES = (
    "cacao_accounting/contabilidad/posting_service.py",
    "cacao_accounting/approval_engine.py",
    "cacao_accounting/control_review_service.py",
)


def _imported_modules(path: Path) -> list[str]:
    """Enumera imports absolutos y relativos declarados en un modulo."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    modules: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            modules.append(node.module)
        elif isinstance(node, ast.Import):
            modules.extend(alias.name for alias in node.names)
    return modules


@pytest.mark.parametrize("module_path", CORE_MODULES)
def test_el_core_no_importa_bancos(module_path):
    """Ningun modulo transversal importa bancos, ni de forma diferida."""
    imports = _imported_modules(Path(module_path))
    bancos_imports = [
        name for name in imports if name == "cacao_accounting.bancos" or name.startswith("cacao_accounting.bancos.")
    ]
    assert bancos_imports == []


def test_el_hook_de_cancelacion_de_pago_se_ejecuta(monkeypatch):
    """El dominio de pagos ejecuta los hooks aportados por Bancos."""
    import cacao_accounting.bancos.services  # noqa: F401
    from cacao_accounting.document_flow import payment as payment_module

    calls = []
    monkeypatch.setattr(payment_module, "_PAYMENT_CANCELLATION_HOOKS", [calls.append])
    payment_module.run_payment_cancellation_hooks("pago")

    assert calls == ["pago"]


def test_la_cancelacion_sin_hooks_falla_cerrado(monkeypatch):
    """Sin manejador registrado la cancelacion no omite la limpieza en silencio."""
    from cacao_accounting.document_flow import payment as payment_module

    monkeypatch.setattr(payment_module, "_PAYMENT_CANCELLATION_HOOKS", [])

    with pytest.raises(ValueError):
        payment_module.run_payment_cancellation_hooks("pago")


def test_la_revision_bancaria_usa_el_ejecutor_registrado(monkeypatch):
    """El servicio de controles delega la revision bancaria en su modulo."""
    import cacao_accounting.bancos.reconciliation_service  # noqa: F401
    from cacao_accounting.control_review_service import _REVIEW_EXECUTORS, _execute

    seen = {}

    def fake_executor(req, user):
        seen["req"] = req
        seen["user"] = user
        return "resultado"

    monkeypatch.setitem(_REVIEW_EXECUTORS, "bank_reconciliation", fake_executor)
    request = SimpleNamespace(document_type="bank_reconciliation", review_payload={})
    user = object()

    assert _execute(request, user) == "resultado"
    assert seen == {"req": request, "user": user}


def test_la_revision_sin_ejecutor_falla_cerrado(monkeypatch):
    """Un tipo de revision sin ejecutor registrado se rechaza."""
    from cacao_accounting.control_review_service import _REVIEW_EXECUTORS, _execute

    monkeypatch.delitem(_REVIEW_EXECUTORS, "bank_reconciliation", raising=False)

    with pytest.raises(ValueError):
        _execute(SimpleNamespace(document_type="bank_reconciliation", review_payload={}), object())


def test_las_cadenas_nuevas_tienen_traduccion_ingles():
    """Las cadenas visibles nuevas del despacho estan en el catalogo ingles."""
    from babel.messages.pofile import read_po

    po_path = Path("cacao_accounting/translations/en/LC_MESSAGES/messages.po")
    with po_path.open(encoding="utf-8") as catalog_file:
        catalog = read_po(catalog_file)

    esperadas = {
        "No hay un ejecutor registrado para el tipo de revisión %(type)s.": (
            "No executor is registered for review type %(type)s."
        ),
        "No hay manejadores registrados para cancelar pagos.": "No handlers are registered to cancel payments.",
    }
    for msgid, traduccion in esperadas.items():
        assert catalog[msgid].string == traduccion
