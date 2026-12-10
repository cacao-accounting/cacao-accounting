"""Pruebas del control de colapso de la barra lateral."""

from pathlib import Path


def test_sidebar_collapse_is_available_on_desktop_without_mobile_state_changes(app, authenticated_client):
    """La página renderiza el control accesible con reglas limitadas a escritorio."""
    response = authenticated_client("admin").get("/app")
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    css = (Path(app.root_path) / "static" / "css" / "cacaoaccounting.css").read_text(encoding="utf-8")

    assert 'id="ca-sidebar-toggle"' in html
    assert 'aria-controls="BarraLateralMenu"' in html
    assert "matchMedia('(min-width: 768px)')" in html
    assert "@media (min-width: 768px)" in css
    assert "html.ca-sidebar-collapsed { --ca-content-margin-left: 64px; }" in css
    assert "@media (max-width: 767.98px)" in css
