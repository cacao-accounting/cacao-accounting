# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Contratos de la PWA: manifiesto instalable y service worker."""

import json
import struct

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def _png_size(payload: bytes) -> tuple[int, int]:
    """Devuelve ancho y alto declarados en el IHDR de un PNG."""
    assert payload.startswith(PNG_SIGNATURE)
    assert payload[12:16] == b"IHDR"
    return struct.unpack(">II", payload[16:24])


def _manifest(client) -> dict:
    response = client.get("/static/manifest.json")
    assert response.status_code == 200
    return json.loads(response.data.decode("utf-8"))


def test_manifest_cumple_criterios_de_instalacion(client):
    """Chrome exige nombre, start_url, display y scope válidos para ofrecer instalar."""
    manifest = _manifest(client)

    assert manifest["name"] == "Cacao Accounting"
    assert manifest["short_name"] == "Cacao"
    assert manifest["start_url"] == "/"
    assert manifest["scope"] == "/"
    assert manifest["display"] == "standalone"
    assert manifest.get("prefer_related_applications", False) is False


def test_manifest_declara_iconos_png_192_y_512(client):
    """Android solo ofrece instalar la PWA si el manifiesto incluye 192px y 512px."""
    manifest = _manifest(client)
    png_icons = {icon["sizes"]: icon for icon in manifest["icons"] if icon["type"] == "image/png"}

    assert "192x192" in png_icons
    assert "512x512" in png_icons
    for icon in png_icons.values():
        assert icon["purpose"] in {"any", "maskable"}


def test_iconos_png_existen_con_el_tamano_declarado(client):
    """Cada icono PNG se sirve y su IHDR coincide con el tamaño del manifiesto."""
    manifest = _manifest(client)
    png_icons = [icon for icon in manifest["icons"] if icon["type"] == "image/png"]

    assert png_icons
    for icon in png_icons:
        response = client.get(icon["src"])
        assert response.status_code == 200
        assert response.content_type == "image/png"
        width, height = _png_size(response.data)
        assert f"{width}x{height}" == icon["sizes"]


def test_manifest_ofrece_icono_maskable(client):
    """Un icono maskable permite que Android aplique su máscara sin recortar el logo."""
    manifest = _manifest(client)
    purposes = {icon.get("purpose", "") for icon in manifest["icons"]}

    assert any("maskable" in purpose.split() for purpose in purposes)


def test_pagina_de_entrada_enlaza_manifest_y_registra_service_worker(client):
    """El manifiesto debe ser descubrible desde la página con la que se llega al sitio."""
    response = client.get("/login")
    assert response.status_code == 200
    html = response.data.decode("utf-8")

    assert 'rel="manifest"' in html
    assert "navigator.serviceWorker.register('/sw.js')" in html


def test_service_worker_se_sirve_desde_la_raiz(client):
    """/sw.js debe servirse como JavaScript y con scope raíz."""
    response = client.get("/sw.js")

    assert response.status_code == 200
    assert response.content_type.startswith("application/javascript")
    assert response.headers["Service-Worker-Allowed"] == "/"
    assert b"'fetch'" in response.data


def test_politica_de_seguridad_permite_manifest_y_worker(client):
    """La CSP no debe bloquear la descarga del manifiesto ni el registro del worker."""
    response = client.get("/ping")
    csp = response.headers["Content-Security-Policy"]

    assert "manifest-src 'self'" in csp
    assert "worker-src 'self'" in csp
