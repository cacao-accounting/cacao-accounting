# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""La base SQLite local no debe quedar legible por otras cuentas del sistema."""

from __future__ import annotations

import os
import stat

import pytest
from sqlalchemy import create_engine, text


@pytest.mark.skipif(os.name == "nt", reason="Los permisos POSIX no aplican en Windows")
def test_la_conexion_sqlite_restringe_el_archivo_al_dueno(tmp_path):
    """Un archivo creado con 0644 pasa a 0600 al abrir la conexión."""
    ruta = tmp_path / "cacao.db"
    ruta.write_bytes(b"")
    os.chmod(ruta, 0o644)

    engine = create_engine(f"sqlite:///{ruta}")
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    finally:
        engine.dispose()

    assert stat.S_IMODE(os.stat(ruta).st_mode) == 0o600
