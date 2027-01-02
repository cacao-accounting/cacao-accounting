"""Ejecuta WeasyPrint en un proceso efímero con concurrencia acotada."""

import json
import subprocess
import sys
from functools import lru_cache
from pathlib import Path
from threading import BoundedSemaphore

from flask import current_app, has_request_context, request

from cacao_accounting.i18n import _
from cacao_accounting.printing.exceptions import TemplateValidationError
from cacao_accounting.site_branding import pdf_logo_assets

_COMMAND = (sys.executable, "-I", str(Path(__file__).with_name("pdf_worker.py")))
_SLOT = BoundedSemaphore(1)


@lru_cache(maxsize=1)
def pdf_available() -> bool:
    """Comprueba la instalación nativa en el intérprete que genera los PDF."""
    try:
        subprocess.run(
            [*_COMMAND, "--probe"],
            check=True,
            timeout=15,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return True


def render_pdf(html: str) -> bytes:
    """Limita la espera y entrega al hijo únicamente HTML y rutas de recursos."""
    unavailable = _("La generación de PDF no está disponible en este entorno; verifique WeasyPrint y sus dependencias.")
    if sys.modules.get("weasyprint", True) is None or not _SLOT.acquire(timeout=5):
        raise TemplateValidationError(unavailable)
    try:
        base = request.url_root if has_request_context() else current_app.config.get("SERVER_NAME") or "http://localhost/"
        header = json.dumps([base, current_app.static_folder, pdf_logo_assets()])
        result = subprocess.run(
            _COMMAND,
            input=(header + "\n" + html).encode(),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=60,
            check=True,
        )
        if not result.stdout.startswith(b"%PDF-"):
            raise TemplateValidationError(unavailable)
        return result.stdout
    except (OSError, subprocess.SubprocessError) as error:
        raise TemplateValidationError(unavailable) from error
    finally:
        _SLOT.release()
