# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""La imagen debe conservar las versiones Cloud fijadas por el proyecto."""

from pathlib import Path
import re


def test_container_does_not_downgrade_cloud_requirements():
    """La compilación del driver C debe usar la versión fijada de psycopg."""
    root = Path(__file__).resolve().parents[1]
    requirements = (root / "requirements.txt").read_text(encoding="utf-8")
    dockerfile = (root / "Dockerfile").read_text(encoding="utf-8")
    version = re.search(r"(?m)^psycopg==([^\s]+)$", requirements)
    assert version is not None
    assert f'"psycopg[c]=={version.group(1)}"' in dockerfile
    assert '"Flask-Limiter[redis]==' not in dockerfile
    assert '"flask-caching==' not in dockerfile
    assert '"redis==' not in dockerfile


def test_container_keeps_wsgi_on_loopback():
    """Solo el proxy del contenedor debe alcanzar Waitress por defecto."""
    dockerfile = (Path(__file__).resolve().parents[1] / "Dockerfile").read_text(encoding="utf-8")
    assert "ENV CACAO_HOST=127.0.0.1" in dockerfile
