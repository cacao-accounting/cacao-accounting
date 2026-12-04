# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2001: la portada de documentación enlaza instalación y CLI correctamente."""

from __future__ import annotations

from html.parser import HTMLParser
from pathlib import Path

DOCS = Path(__file__).resolve().parents[1] / "docs"
HOME = DOCS / "theme_override_home" / "home.html"
CLI_DOC = DOCS / "cacaoctl.md"
CLI_URL = "https://github.com/cacao-accounting/cacao-accounting/blob/main/docs/cacaoctl.md"


class _AnchorParser(HTMLParser):
    """Recopila el texto visible y el destino de los enlaces de la portada."""

    def __init__(self) -> None:
        super().__init__()
        self.anchors: list[tuple[str | None, str]] = []
        self._current_href: str | None = None
        self._current_text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "a":
            self._current_href = dict(attrs).get("href")
            self._current_text = []

    def handle_data(self, data: str) -> None:
        if self._current_href is not None:
            self._current_text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._current_href is not None:
            label = " ".join("".join(self._current_text).split())
            self.anchors.append((self._current_href, label))
            self._current_href = None
            self._current_text = []


def _home_anchors() -> list[tuple[str | None, str]]:
    """Devuelve destinos y etiquetas semánticas de los enlaces de portada."""
    parser = _AnchorParser()
    parser.feed(HOME.read_text(encoding="utf-8"))
    return parser.anchors


def test_la_portada_enlaza_la_guia_de_instalacion_vigente():
    """La acción de instalación apunta a la guía de configuración publicada."""
    assert (
        "https://cacao-accounting.github.io/cacao-accounting/setup/",
        "Guía de Instalación",
    ) in _home_anchors()


def test_la_tarjeta_cli_enlaza_la_guia_versionada():
    """La tarjeta del CLI enlaza a su guía versionada."""
    assert (CLI_URL, "aquí") in _home_anchors()
