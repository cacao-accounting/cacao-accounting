# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Contrato del despliegue con buildpacks de Heroku.

El buildpack de Python solo instala las dependencias de ``requirements.txt``.
Por eso el despliegue necesita, además del Procfile, un hook ``post_compile``
que instale el paquete (y el comando ``cacaoctl`` usado en el Procfile) y los
catálogos de traducción; y un ``Aptfile`` con las bibliotecas de sistema de
WeasyPrint, libmagic y libpq.

``requirements.txt`` debe contener la base de escritorio más los extras de
modo Cloud, porque el buildpack Cloud Native instala exactamente ese archivo
y no ejecuta el hook.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tomllib

RAIZ = Path(__file__).resolve().parents[1]
PROCFILE = RAIZ / "Procfile"
APTFILE = RAIZ / "Aptfile"
APP_JSON = RAIZ / "app.json"
POST_COMPILE = RAIZ / "bin" / "post_compile"
PYTHON_VERSION = RAIZ / ".python-version"
SLUGIGNORE = RAIZ / ".slugignore"


def _procesos() -> dict[str, str]:
    """Lee el Procfile como un mapa tipo de proceso → comando."""
    procesos: dict[str, str] = {}
    for linea in PROCFILE.read_text(encoding="utf-8").splitlines():
        linea = linea.strip()
        if not linea or linea.startswith("#") or ":" not in linea:
            continue
        tipo, comando = linea.split(":", 1)
        procesos[tipo.strip()] = comando.strip()
    return procesos


def test_procfile_declara_web_y_release():
    """`web` sirve la aplicación y `release` prepara la base antes del despliegue."""
    procesos = _procesos()
    assert procesos["web"] == "python -m cacao_accounting"
    assert "db init" in procesos["release"]
    assert "db migrate" in procesos["release"]


def test_version_de_python_soportada_por_el_buildpack():
    """El buildpack exige una versión declarada explícitamente."""
    version = PYTHON_VERSION.read_text(encoding="utf-8").strip()
    assert version.count(".") == 1, "se recomienda la forma mayor.menor para recibir parches"
    mayor, menor = (int(parte) for parte in version.split("."))
    assert (mayor, menor) >= (3, 12), "cacao_accounting requiere Python >= 3.12"


def test_aptfile_incluye_las_bibliotecas_de_sistema():
    """WeasyPrint, libmagic y la compilación de psycopg requieren paquetes apt."""
    paquetes = {
        linea.strip()
        for linea in APTFILE.read_text(encoding="utf-8").splitlines()
        if linea.strip() and not linea.strip().startswith("#")
    }
    for requerido in (
        "libmagic1",
        "libpq-dev",
        "libpango-1.0-0",
        "libpangoft2-1.0-0",
        "libharfbuzz-subset0",
        "nodejs",
        "npm",
    ):
        assert requerido in paquetes, f"falta {requerido} en Aptfile"


def test_post_compile_instala_paquete_y_compila_traducciones(tmp_path):
    """El hook completa el slug con lo que el buildpack de Python no instala.

    Los assets del frontend se sirven por CDN en producción, por eso el hook
    no instala ``node_modules``.
    """
    pip_directory = tmp_path / "bin"
    pip_directory.mkdir()
    pip_log = tmp_path / "pip-arguments.txt"
    pip_stub = pip_directory / "pip"
    pip_stub.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$CACAO_TEST_PIP_LOG"\n', encoding="utf-8")
    pip_stub.chmod(0o755)

    translation_root = tmp_path / "cacao_accounting" / "translations"
    for source in (RAIZ / "cacao_accounting" / "translations").glob("*/LC_MESSAGES/messages.po"):
        target = translation_root / source.parent.parent.name / "LC_MESSAGES" / source.name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)

    environment = os.environ.copy()
    environment["PATH"] = f"{pip_directory}{os.pathsep}{Path(sys.executable).parent}{os.pathsep}{environment['PATH']}"
    environment["CACAO_TEST_PIP_LOG"] = str(pip_log)
    result = subprocess.run(
        ["bash", str(POST_COMPILE)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        env=environment,
        timeout=120,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert pip_log.read_text(encoding="utf-8").splitlines() == ["install", "--no-cache-dir", "--no-input", "."]
    catalogs = list(translation_root.glob("*/LC_MESSAGES/messages.mo"))
    assert catalogs
    assert len(catalogs) == len(list(translation_root.glob("*/LC_MESSAGES/messages.po")))


def test_post_compile_aborta_si_falla_instalacion(tmp_path):
    """Un fallo de instalación detiene el build antes de compilar catálogos."""
    pip_directory = tmp_path / "bin"
    pip_directory.mkdir()
    pip_stub = pip_directory / "pip"
    pip_stub.write_text("#!/bin/sh\nexit 7\n", encoding="utf-8")
    pip_stub.chmod(0o755)

    environment = os.environ.copy()
    environment["PATH"] = f"{pip_directory}{os.pathsep}{Path(sys.executable).parent}{os.pathsep}{environment['PATH']}"
    result = subprocess.run(
        ["bash", str(POST_COMPILE)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        env=environment,
        timeout=120,
        check=False,
    )

    assert result.returncode == 7
    assert "Compilando catálogos" not in result.stdout
    assert not (tmp_path / "cacao_accounting" / "translations").exists()


def test_app_json_declara_buildpacks_y_variables_requeridas():
    """`app.json` permite desplegar con un clic y documenta la configuración."""
    manifesto = json.loads(APP_JSON.read_text(encoding="utf-8"))
    urls = [buildpack["url"] for buildpack in manifesto["buildpacks"]]
    assert urls == ["heroku-community/apt", "heroku/python"], "apt debe ejecutarse antes que python"
    assert "web" in manifesto["formation"]
    assert manifesto["env"]["CACAO_USER"]["required"] is True
    assert manifesto["env"]["CACAO_PSWD"]["required"] is True
    assert "DATABASE" in {addon["as"] for addon in manifesto["addons"]}


def test_requirements_separa_base_y_cloud():
    """La base (desktop) vive aparte y requirements.txt la incluye con Cloud.

    El buildpack CNB instala solo ``requirements.txt``, así que los drivers de
    base de datos deben estar en ese archivo y no únicamente en el extra cloud.
    """
    base = (RAIZ / "requirements-base.txt").read_text(encoding="utf-8")
    completo = (RAIZ / "requirements.txt").read_text(encoding="utf-8")

    paquetes_base = {
        linea.strip().split("==")[0] for linea in base.splitlines() if linea.strip() and not linea.strip().startswith("#")
    }
    assert "psycopg" not in paquetes_base, "desktop no requiere el driver PostgreSQL"
    assert "sqlalchemy" in paquetes_base

    paquetes_completos = {
        linea.strip().split("==")[0].split(">")[0].split("[")[0]
        for linea in completo.splitlines()
        if linea.strip() and not linea.strip().startswith("#")
    }
    # requirements.txt es la base + los extras cloud.
    assert paquetes_base.issubset(paquetes_completos)
    for extra in ("psycopg", "PyMySQL", "Flask-Limiter", "flask-caching", "redis"):
        assert extra in paquetes_completos, f"falta {extra} en requirements.txt"


def test_pyproject_declara_dependencias_desde_la_base():
    """El paquete se construye con las dependencias de escritorio."""
    proyecto = tomllib.loads((RAIZ / "pyproject.toml").read_text(encoding="utf-8"))

    assert proyecto["project"]["dynamic"] == ["version", "dependencies"]
    assert proyecto["tool"]["setuptools"]["dynamic"]["dependencies"]["file"] == ["requirements-base.txt"]


def test_slugignore_excluye_un_segundo_gestor_de_dependencias():
    """El buildpack aborta si encuentra requirements.txt y uv.lock a la vez."""
    contenido = SLUGIGNORE.read_text(encoding="utf-8")
    assert "uv.lock" in contenido
    assert "/tests" in contenido.replace("tests/", "/tests")
