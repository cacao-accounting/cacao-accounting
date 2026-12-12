# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""La imagen no ejecuta migraciones implícitas durante el arranque."""

from pathlib import Path


def test_container_entrypoint_does_not_migrate_existing_database():
    """La evolución del esquema requiere un paso explícito del operador."""
    entrypoint = (Path(__file__).resolve().parents[1] / "docker-entry-point.sh").read_text(encoding="utf-8")
    assert 'command()" db migrate' not in entrypoint
