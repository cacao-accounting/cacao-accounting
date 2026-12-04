# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2346: verificación ejecutable de la pila Compose con PostgreSQL real.

La prueba está desactivada por defecto para no construir imágenes en la suite
normal. Se ejecuta en un host/CI con Docker Compose o Podman Compose:

    RUN_DEPLOY_TESTS=1 pytest -m deploy tests/test_compose_postgres_stack.py

Usa un proyecto, contraseña, volúmenes y red exclusivos; no reutiliza ni elimina
volúmenes ajenos. El cleanup ejecuta ``down`` sin ``-v`` para conservar los
volúmenes del proyecto.
"""

from __future__ import annotations

import importlib.util
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
COMPOSE_FILE = ROOT / "docker-compose.yml"

pytestmark = pytest.mark.deploy


def _redact(value: str, secrets_to_redact: tuple[str, ...] | str) -> str:
    """Elimina todos los secretos de la salida antes de exponerla en un fallo."""
    secrets = (secrets_to_redact,) if isinstance(secrets_to_redact, str) else secrets_to_redact
    for secret in secrets:
        if secret:
            value = value.replace(secret, "<redacted>")
    return value


def _run(
    command: list[str],
    *,
    timeout: int,
    secret: tuple[str, ...] | str = "",
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    """Ejecuta un comando capturando salida y redactando el secreto."""
    try:
        completed = subprocess.run(
            command,
            cwd=ROOT,
            text=True,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        stdout = exc.stdout.decode(errors="replace") if isinstance(exc.stdout, bytes) else exc.stdout or ""
        stderr = exc.stderr.decode(errors="replace") if isinstance(exc.stderr, bytes) else exc.stderr or ""
        output = _redact(f"{stdout}\n{stderr}", secret)
        secret = ""
        raise AssertionError(f"Comando superó el timeout de {timeout}s: {' '.join(command)}\n{output}") from None
    completed.stdout = _redact(completed.stdout, secret)
    completed.stderr = _redact(completed.stderr, secret)
    secret = ""
    if check and completed.returncode != 0:
        output = f"{completed.stdout}\n{completed.stderr}"
        raise AssertionError(f"Comando falló ({completed.returncode}): {' '.join(command)}\n{output}")
    return completed


def _available_host_port() -> int:
    """Obtiene un puerto libre para evitar colisiones con servicios del host."""
    with socket.socket() as candidate:
        candidate.bind(("127.0.0.1", 0))
        return int(candidate.getsockname()[1])


def _compose_command() -> list[str]:
    """Detecta Docker Compose, Podman Compose o el módulo podman_compose."""
    candidates = [["docker", "compose"], ["podman", "compose"], ["podman-compose"]]
    if importlib.util.find_spec("podman_compose") is not None:
        candidates.append([sys.executable, "-m", "podman_compose"])
    for command in candidates:
        if command[0].startswith("/") or shutil.which(command[0]):
            result = _run([*command, "version"], timeout=30, check=False)
            if result.returncode == 0:
                return command
    pytest.skip("No hay Docker Compose ni Podman Compose disponible.")


def _wait_login(port: int, timeout: float = 240.0) -> str:
    """Espera una página de inicio de sesión accesible y devuelve su HTML."""
    deadline = time.monotonic() + timeout
    last_status = 0
    last_error = ""
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/login", timeout=5) as response:
                last_status = response.status
                if last_status == 200:
                    return response.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            last_status = exc.code
        except OSError as exc:
            last_error = str(exc)
        time.sleep(2)
    raise AssertionError(f"/login no respondió 200; último estado={last_status} error={last_error}")


def _volume_names(compose: list[str], project: str) -> list[str]:
    """Lista volúmenes del motor subyacente para verificar que down no los borró."""
    engine = "podman" if "podman" in " ".join(compose).lower() else "docker"
    result = _run([engine, "volume", "ls", "--format", "{{.Name}}"], timeout=30)
    needles = {project, project.replace("-", "_")}
    return [line.strip() for line in result.stdout.splitlines() if any(needle in line for needle in needles)]


def test_compose_postgres_stack_real(tmp_path: Path) -> None:
    """Construye, levanta, conecta, migra, responde y limpia sin borrar volúmenes."""
    if os.environ.get("RUN_DEPLOY_TESTS") != "1":
        pytest.skip("Defina RUN_DEPLOY_TESTS=1 para ejecutar la verificación de despliegue.")

    compose = _compose_command()
    project = f"cacao2346-{secrets.token_hex(4)}"
    db_password = f"{secrets.token_urlsafe(18)}!@#?"
    app_password = f"{secrets.token_urlsafe(18)}!@#?"
    secret_key = secrets.token_urlsafe(32)
    private_values = (db_password, app_password, secret_key)
    host_port = _available_host_port()
    env_file = tmp_path / "compose.env"
    compose_file = ROOT / f".docker-compose-test-{project}.yml"
    compose_text = COMPOSE_FILE.read_text(encoding="utf-8")
    host_binding = '      - "80:80"'
    if compose_text.count(host_binding) != 1:
        raise AssertionError("Se esperaba un único puerto HTTP publicado en docker-compose.yml")
    with compose_file.open("x", encoding="utf-8") as test_compose:
        test_compose.write(compose_text.replace(host_binding, f'      - "127.0.0.1:{host_port}:80"'))
    env_file.write_text(
        "\n".join(
            [
                f"DB_USER={project.replace('-', '_')}",
                f"DB_PASSWORD={db_password}",
                f"DB_NAME=cacaodb_{project.replace('-', '_')}",
                "CACAO_USER=admin2346",
                f"CACAO_PSWD={app_password}",
                f"SECRET_KEY={secret_key}",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    env_file.chmod(0o600)
    base = [*compose, "-p", project, "--env-file", str(env_file), "-f", str(compose_file)]
    stack_started = False

    try:
        config = _run([*base, "config"], timeout=120, secret=private_values)
        assert "postgres:16-alpine" in config.stdout
        assert f"127.0.0.1:{host_port}:80" in config.stdout

        _run([*base, "up", "-d", "--build"], timeout=1800, secret=private_values)
        stack_started = True
        login_page = _wait_login(host_port)
        assert 'name="usuario"' in login_page
        assert 'name="acceso"' in login_page

        database_check = _run(
            [
                *base,
                "exec",
                "-T",
                "app",
                "/usr/bin/python3.12",
                "-c",
                (
                    "import os, psycopg;"
                    "conn=psycopg.connect(host='db', dbname=os.environ['CACAO_DB_NAME'],"
                    " user=os.environ['CACAO_DB_USER'], password=os.environ['CACAO_DB_PASSWORD']);"
                    "cur=conn.cursor();"
                    "cur.execute('select version()');"
                    "version=cur.fetchone()[0];"
                    "cur.execute(\"select count(*) from information_schema.tables where table_schema='public'\");"
                    "tables=cur.fetchone()[0];"
                    "cur.execute('select version_num from alembic_version');"
                    "revision=cur.fetchone()[0];"
                    "print(f'postgres={version.split(chr(44), 1)[0]} tables={tables} alembic={revision}')"
                ),
            ],
            timeout=120,
            secret=private_values,
        )
        assert "postgres=PostgreSQL 16" in database_check.stdout
        table_count = re.search(r"\btables=(\d+)\b", database_check.stdout)
        assert table_count is not None and int(table_count.group(1)) > 0
        assert re.search(r"\balembic=\S+", database_check.stdout) is not None

        state = _run([*base, "ps"], timeout=60, secret=private_values)
        assert "app" in state.stdout
        assert "db" in state.stdout
        assert re.search(r"healthy", state.stdout) is not None
    finally:
        try:
            teardown = _run([*base, "down"], timeout=300, secret=private_values, check=False)
            if stack_started:
                assert teardown.returncode == 0, teardown.stderr
                volumes = _volume_names(compose, project)
                assert any("postgres_data" in name for name in volumes), volumes
                assert any("redis_data" in name for name in volumes), volumes
        finally:
            compose_file.unlink(missing_ok=True)
