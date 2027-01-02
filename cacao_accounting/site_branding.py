# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Configuración global y resolución segura del logo del sitio.

El logo se persiste como un archivo propio bajo ``instance/branding`` y su
nombre content-addressed se guarda en ``CacaoConfig``. Así el recurso público
se sirve por una ruta controlada, cambia de URL cuando cambia el contenido y
puede resolverse localmente durante la generación de PDF sin habilitar acceso
HTTP genérico ni rutas arbitrarias.

La lectura no crea carpetas ni propaga fallos de E/S, se memoiza una vez por
petición y el cambio de configuración se escribe por la ruta ORM auditada.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import uuid
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import Any
from urllib.parse import urlsplit

from flask import Blueprint, abort, current_app, has_app_context, has_request_context, request, send_file, url_for
from sqlalchemy.exc import SQLAlchemyError

from cacao_accounting.database import CacaoConfig, database
from cacao_accounting.i18n import _

SITE_LOGO_CONFIG_KEY = "site_logo_file"
_LOGO_REQUEST_CACHE_KEY = "cacao_accounting.site_logo"
_logo_generation_lock = Lock()
_logo_generation = 0
SITE_LOGO_MAX_BYTES = 2 * 1024 * 1024
SITE_LOGO_ROUTE_PATH = "/site-logo"
DEFAULT_LOGO_STATIC = "media/brand.svg"
DEFAULT_LOGO_DARK_STATIC = "media/brand-dark.svg"
DEFAULT_LOGO_VERSION = "20260828-2"

_LOGO_FILENAME = re.compile(r"^logo-[0-9a-f]{16}\.(png|jpg|webp)$")
_LOGO_EXTENSION_BY_MIME = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/webp": "webp",
}
_LOGO_MIME_BY_EXTENSION = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "webp": "image/webp",
}

site_branding = Blueprint("site_branding", __name__)


class SiteBrandingError(ValueError):
    """Error controlado al validar o almacenar el logo del sitio."""


@dataclass(frozen=True)
class SiteLogo:
    """Logo configurado del sitio y su archivo propio ya validado."""

    filename: str
    path: Path
    mime_type: str


def _branding_folder() -> Path:
    """Devuelve la ruta de la carpeta de branding sin crearla ni modificarla."""
    configured = current_app.config.get("SITE_BRANDING_FOLDER")
    return Path(str(configured)) if configured else Path(current_app.instance_path) / "branding"


def _ensure_branding_folder() -> Path:
    """Crea la carpeta propia de branding con permisos restrictivos."""
    folder = _branding_folder()
    folder.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        try:
            os.chmod(folder, 0o700)
        except OSError:
            pass
    return folder


def _safe_rollback() -> None:
    """Revierte la sesión sin propagar el fallo de una conexión ya inutilizable."""
    try:
        database.session.rollback()
    except (SQLAlchemyError, RuntimeError):
        pass


def _configured_logo_value() -> str | None:
    """Lee el nombre de archivo configurado, tolerando esquemas no inicializados."""
    if not has_app_context():
        return None
    try:
        query = database.select(CacaoConfig.value).filter_by(key=SITE_LOGO_CONFIG_KEY)
        value = database.session.execute(query).scalar_one_or_none()
    except (SQLAlchemyError, RuntimeError):
        _safe_rollback()
        return None
    if value is None:
        return None
    candidate = str(value).strip()
    return candidate or None


def _resolve_site_logo() -> SiteLogo | None:
    """Resuelve el logo configurado sin crear carpetas ni propagar fallos de E/S."""
    if not has_app_context():
        return None
    filename = _configured_logo_value()
    if not filename or not _LOGO_FILENAME.match(filename):
        return None
    extension = filename.rsplit(".", 1)[-1]
    folder = _branding_folder()
    try:
        candidate = (folder / filename).resolve()
        if not candidate.is_relative_to(folder.resolve()) or not candidate.is_file():
            return None
    except OSError:
        return None
    return SiteLogo(
        filename=filename,
        path=candidate,
        mime_type=_LOGO_MIME_BY_EXTENSION[extension],
    )


def get_site_logo() -> SiteLogo | None:
    """Resuelve el logo configurado si el archivo propio existe y es válido.

    La resolución se memoiza en el entorno de la petición para que la navbar, el
    inicio de sesión y la impresión no repitan la consulta de configuración ni
    el acceso a disco. La memoización se descarta cuando cambia la configuración
    en el proceso, incluso si el contexto de petición sigue vigente; fuera de una
    petición se resuelve siempre de nuevo.
    """
    if not has_request_context():
        return _resolve_site_logo()
    environ = request.environ
    cached = environ.get(_LOGO_REQUEST_CACHE_KEY)
    if isinstance(cached, tuple) and cached[0] == _current_generation():
        memoized: SiteLogo | None = cached[1]
        return memoized
    logo = _resolve_site_logo()
    environ[_LOGO_REQUEST_CACHE_KEY] = (_current_generation(), logo)
    return logo


def _current_generation() -> int:
    """Devuelve la generación vigente de la configuración del logo."""
    return _logo_generation


def _invalidate_request_cache() -> None:
    """Descarta el logo memoizado en la petición actual y en cualquier otra."""
    global _logo_generation
    with _logo_generation_lock:
        _logo_generation += 1
    if has_request_context():
        request.environ.pop(_LOGO_REQUEST_CACHE_KEY, None)


def _validate_logo_upload(file_storage: Any) -> tuple[str, str, Path]:
    """Valida una carga real de imagen y devuelve MIME, extensión y temporal."""
    from cacao_accounting.attachment_service import AttachmentError, validate_upload

    if not file_storage or not getattr(file_storage, "filename", None):
        raise SiteBrandingError(_("No se seleccionó una imagen."))
    original_extension = os.path.splitext(str(file_storage.filename))[1].lower()
    if original_extension not in {".png", ".jpg", ".jpeg", ".webp"}:
        raise SiteBrandingError(_("Formato de imagen no permitido. Use PNG, JPG o WEBP."))
    try:
        validated = validate_upload(file_storage, max_bytes=SITE_LOGO_MAX_BYTES)
    except AttachmentError as exc:
        raise SiteBrandingError(str(exc)) from exc
    return validated.mime_type, _LOGO_EXTENSION_BY_MIME[validated.mime_type], Path(validated.temp_path)


def _discard_temp(path: Path) -> None:
    """Elimina un archivo temporal sin afectar el resultado de la carga."""
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def _unlink_logo_file(filename: str | None) -> None:
    """Elimina un logo anterior solo si su nombre pertenece al formato propio."""
    if not filename or not _LOGO_FILENAME.match(filename):
        return
    folder = _branding_folder()
    try:
        candidate = (folder / filename).resolve()
        if not candidate.is_relative_to(folder.resolve()) or not candidate.is_file():
            return
        candidate.unlink()
    except OSError:
        pass


def _persist_logo_value(value: str) -> None:
    """Escribe el nombre configurado por la ruta ORM auditada y confirma.

    La restricción única de ``CacaoConfig.key`` impide claves duplicadas: una
    carrera entre dos cargas simultáneas hace fallar a la perdedora con
    ``IntegrityError`` en lugar de dejar valores divergentes.
    """
    row = database.session.execute(database.select(CacaoConfig).filter_by(key=SITE_LOGO_CONFIG_KEY)).scalar_one_or_none()
    if row is None:
        database.session.add(CacaoConfig(key=SITE_LOGO_CONFIG_KEY, value=value))
    else:
        row.value = value
    database.session.commit()


def save_site_logo(file_storage: Any) -> SiteLogo:
    """Valida, almacena y activa un nuevo logo global del sitio."""
    mime_type, extension, temporary = _validate_logo_upload(file_storage)
    digest = hashlib.sha256(temporary.read_bytes()).hexdigest()[:16]
    filename = f"logo-{digest}.{extension}"
    folder = _ensure_branding_folder()
    destination = folder / filename
    pending = folder / f".upload-{uuid.uuid4().hex}.tmp"
    previous_filename = _configured_logo_value()
    try:
        shutil.copyfile(temporary, pending)
        os.replace(pending, destination)
        if os.name != "nt":
            try:
                os.chmod(destination, 0o600)
            except OSError:
                pass
        _persist_logo_value(filename)
    except Exception:
        database.session.rollback()
        _discard_temp(pending)
        if filename != previous_filename:
            _unlink_logo_file(filename)
        raise
    finally:
        _discard_temp(temporary)
        _invalidate_request_cache()
    if previous_filename and previous_filename != filename:
        _unlink_logo_file(previous_filename)
    return SiteLogo(filename=filename, path=destination.resolve(), mime_type=mime_type)


def clear_site_logo() -> bool:
    """Desactiva el logo propio y restaura el branding predeterminado de Cacao."""
    previous_filename = _configured_logo_value()
    _persist_logo_value("")
    _invalidate_request_cache()
    if not previous_filename:
        return False
    _unlink_logo_file(previous_filename)
    return True


def _route_path(filename: str) -> str:
    """Construye la ruta pública del logo sin depender de un request activo."""
    if has_request_context():
        return url_for("site_branding.site_logo", filename=filename)
    return f"{SITE_LOGO_ROUTE_PATH}/{filename}"


def _static_path(filename: str, versioned: bool = True) -> str:
    """Construye la ruta pública del branding estático de Cacao."""
    if has_request_context():
        path = url_for("static", filename=filename)
    else:
        static_path = "/static"
        if has_app_context():
            static_path = str(current_app.static_url_path or "/static")
        path = f"{static_path}/{filename}"
    return f"{path}?v={DEFAULT_LOGO_VERSION}" if versioned else path


def _absolute_url(path: str, endpoint: str, **values: object) -> str:
    """Convierte una ruta pública en URL absoluta conservando la base configurada."""
    if has_app_context():
        base = str(current_app.config.get("PUBLIC_BASE_URL") or "").rstrip("/")
        if base:
            return f"{base}{path}"
    if has_request_context():
        try:
            return url_for(endpoint, _external=True, **values)
        except RuntimeError:
            pass
    if has_app_context():
        server_name = str(current_app.config.get("SERVER_NAME") or "").strip()
        if server_name:
            scheme = str(current_app.config.get("PREFERRED_URL_SCHEME") or "http")
            return f"{scheme}://{server_name}{path}"
    return f"http://localhost{path}"


def current_logo_absolute_url() -> str:
    """Devuelve la URL pública absoluta del logo actual del sitio.

    Usa el logo configurado cuando existe; en su ausencia mantiene el branding
    predeterminado de Cacao. Si no hay petición activa devuelve la ruta
    relativa como fallback determinista para muestras y validación de plantillas.
    """
    logo = get_site_logo()
    if logo is not None:
        return _absolute_url(
            _route_path(logo.filename),
            "site_branding.site_logo",
            filename=logo.filename,
        )
    return _absolute_url(_static_path(DEFAULT_LOGO_STATIC), "static", filename=DEFAULT_LOGO_STATIC)


def site_logo_url() -> str:
    """Resuelve la URL relativa del logo para las páginas web."""
    logo = get_site_logo()
    if logo is not None:
        return _route_path(logo.filename)
    return _static_path(DEFAULT_LOGO_STATIC)


def site_logo_dark_url() -> str:
    """Resuelve la variante oscura o repite el logo personalizado configurado."""
    logo = get_site_logo()
    if logo is not None:
        return _route_path(logo.filename)
    return _static_path(DEFAULT_LOGO_DARK_STATIC)


def site_logo_is_custom() -> bool:
    """Indica si existe un logo propio distinto del branding predeterminado."""
    return get_site_logo() is not None


def pdf_logo_assets() -> dict[str, str]:
    """Permite al trabajador de PDF leer solo el archivo del logo activo.

    El mapeo asocia la ruta pública exacta con el archivo local propio. No es
    una lista de rutas configurables por plantilla: se deriva de la
    configuración vigente y se pasa al proceso hijo como allowlist explícita.
    """
    if not has_app_context():
        return {}
    logo = get_site_logo()
    if logo is not None:
        path = urlsplit(_route_path(logo.filename)).path
        return {path: str(logo.path)}
    static_folder = Path(str(current_app.static_folder or "")).resolve()
    fallback = (static_folder / DEFAULT_LOGO_STATIC).resolve()
    if not fallback.is_relative_to(static_folder) or not fallback.is_file():
        return {}
    return {f"/static/{DEFAULT_LOGO_STATIC}": str(fallback)}


@site_branding.route("/site-logo/<filename>")
def site_logo(filename: str):
    """Sirve únicamente el archivo del logo configurado a visitantes públicos."""
    logo = get_site_logo()
    if logo is None or filename != logo.filename:
        abort(404)
    response = send_file(
        logo.path,
        mimetype=logo.mime_type,
        conditional=True,
        etag=True,
        max_age=31536000,
    )
    response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    return response
