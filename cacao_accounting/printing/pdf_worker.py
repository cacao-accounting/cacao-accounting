"""Renderiza un único PDF en un intérprete sin cargar la aplicación Flask."""

import json
import sys
from pathlib import Path
from typing import Any
from urllib.parse import SplitResult, unquote, urlsplit


class _PrintPDFURLFetcher:
    """Fetch inline data and app-owned static files, never network resources."""

    # WeasyPrint 70 reads this flag when its URL wrapper handles fetch errors.
    # Errors stay non-fatal so rejected remote assets cannot break PDF output.
    _fail_on_errors = False

    def __init__(
        self,
        base_url: str,
        static_folder: str | None,
        allowed_logo_assets: dict[str, str] | None = None,
    ) -> None:
        from weasyprint.urls import URLFetcher, path2url

        self._data_fetcher = URLFetcher(allowed_protocols={"data"})
        self.base = urlsplit(base_url)
        self.static_root = Path(static_folder).resolve() if static_folder else None
        self.file_fetcher = URLFetcher(allowed_protocols={"file"})
        self._path2url = path2url
        self.allowed_logo_assets = {
            str(path): Path(local_path).resolve()
            for path, local_path in (allowed_logo_assets or {}).items()
            if isinstance(path, str) and path.startswith("/") and local_path
        }

    def __call__(self, url: str) -> Any:
        """Resolve an approved resource or reject the request before I/O."""
        parts = urlsplit(url)
        if parts.scheme.lower() == "data":
            return self._data_fetcher(url)
        logo_path = self._configured_logo_path(parts)
        if logo_path is not None:
            return self.file_fetcher(self._path2url(str(logo_path)))
        if not self._has_application_origin(parts):
            raise ValueError("PDF resource is outside the application static assets")

        static_path = self._static_path(parts.path)
        if static_path is None:
            raise ValueError("PDF resource is outside the application static assets")
        return self.file_fetcher(self._path2url(str(static_path)))

    def _configured_logo_path(self, parts: SplitResult) -> Path | None:
        """Resolve only the exact logo asset allowlisted by the application."""
        if parts.scheme.lower() not in {"http", "https"} or parts.username or parts.password:
            return None
        candidate = self.allowed_logo_assets.get(parts.path)
        if candidate is None or not candidate.is_file():
            return None
        return candidate

    def _has_application_origin(self, parts: SplitResult) -> bool:
        """Return whether a resource URL shares the request origin."""
        if parts.scheme.lower() not in {"http", "https"} or not parts.hostname or parts.username or parts.password:
            return False
        return self._origin(parts) == self._origin(self.base)

    @staticmethod
    def _origin(parts: SplitResult) -> tuple[str, str, int]:
        """Normalize the default HTTP port when comparing origins."""
        scheme = parts.scheme.lower()
        try:
            port = parts.port
        except ValueError:
            return scheme, (parts.hostname or "").lower(), -1
        if port is None:
            port = 443 if scheme == "https" else 80
        return scheme, (parts.hostname or "").lower(), port

    def _static_path(self, url_path: str) -> Path | None:
        """Map only contained files beneath Flask's `/static/` directory."""
        static_prefix = "/static/"
        if self.static_root is None or not url_path.startswith(static_prefix):
            return None
        candidate = (self.static_root / unquote(url_path[len(static_prefix) :])).resolve()
        if not candidate.is_relative_to(self.static_root) or not candidate.is_file():
            return None
        return candidate


def main() -> None:
    """Recibe HTML y contexto de recursos por stdin y devuelve PDF binario."""
    from weasyprint import HTML

    if sys.argv[1:] == ["--probe"]:
        return
    header = json.loads(sys.stdin.buffer.readline())
    base, folder = header[0], header[1]
    allowed_logo_assets = header[2] if len(header) > 2 else {}
    fetcher = _PrintPDFURLFetcher(base, folder, allowed_logo_assets)
    document = HTML(string=sys.stdin.buffer.read().decode("utf-8"), base_url=base, url_fetcher=fetcher)
    document.write_pdf(target=sys.stdout.buffer)


if __name__ == "__main__":
    main()
