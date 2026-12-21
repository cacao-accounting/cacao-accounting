# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2752: borrar un maestro con dependencias no responde 500."""

from __future__ import annotations

from cacao_accounting.contabilidad.routes import _reject_delete_with_dependencies
from cacao_accounting.database import Accounts, database
from cacao_accounting.i18n import _l


def test_dependencias_lazy_se_presentan_como_texto(entorno_contable_aislado):
    """El aviso acepta etiquetas perezosas y conserva el registro."""
    app = entorno_contable_aislado.app
    with app.test_request_context("/"):
        rejected = _reject_delete_with_dependencies(
            _l("el libro contable"),
            [(_l("cuentas contables"), database.select(Accounts.id))],
        )

    assert rejected is True
