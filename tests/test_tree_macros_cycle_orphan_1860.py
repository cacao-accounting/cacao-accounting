# SPDX-License-Identifier: Apache-2.0
"""#1860/#2383: render_tree tolera ciclos, huérfanos y jerarquías profundas."""

from __future__ import annotations

from flask import render_template_string


def _render(app, roots, all_nodes, max_depth: int | None = None):
    """Renderiza el macro con el límite de profundidad indicado."""
    extra = ", max_depth=max_depth" if max_depth is not None else ""
    tpl = f"""
    {{% from 'contabilidad/tree_macros.html' import render_tree with context %}}
    {{{{ render_tree(roots, all_nodes, parent_key='parent', id_key='id', icon='bi-folder'{extra}) }}}}
    """
    with app.test_request_context("/"):
        return render_template_string(tpl, roots=roots, all_nodes=all_nodes, max_depth=max_depth)


def test_render_tree_detects_cycle_without_500(app):
    """Un ciclo A->B->A no debe romper el render y debe mostrar diagnóstico."""
    a = {"id": "A", "code": "A", "name": "Nodo A", "parent": "B", "url": "/a", "badges": []}
    b = {"id": "B", "code": "B", "name": "Nodo B", "parent": "A", "url": "/b", "badges": []}
    html = _render(app, roots=[], all_nodes=[a, b])
    assert "Nodo A" in html or "Nodo B" in html
    assert "Ciclo jerárquico" in html
    assert "RecursionError" not in html


def test_render_tree_shows_orphan_with_warning(app):
    """Nodo cuyo padre no existe no debe desaparecer silenciosamente."""
    orphan = {
        "id": "O1",
        "code": "O1",
        "name": "Nodo huérfano",
        "parent": "MISSING",
        "url": "/o1",
        "badges": [],
    }
    html = _render(app, roots=[], all_nodes=[orphan])
    assert "Nodo huérfano" in html
    assert "Padre no encontrado" in html


def test_render_tree_preserves_orphan_children_without_cycle(app):
    """Los hijos de una raíz huérfana se representan y no se marcan como ciclo."""
    orphan = {"id": "O1", "code": "O1", "name": "Raíz huérfana", "parent": "MISSING", "url": "/o1", "badges": []}
    child = {"id": "O1-H", "code": "O1-H", "name": "Hijo huérfano", "parent": "O1", "url": "/o1h", "badges": []}
    grandchild = {
        "id": "O1-H2",
        "code": "O1-H2",
        "name": "Nieto huérfano",
        "parent": "O1-H",
        "url": "/o1h2",
        "badges": [],
    }
    html = _render(app, roots=[], all_nodes=[orphan, child, grandchild])
    assert "Raíz huérfana" in html
    assert "Hijo huérfano" in html
    assert "Nieto huérfano" in html
    assert "Padre no encontrado" in html
    assert "Ciclo jerárquico" not in html
    assert "Profundidad máxima alcanzada" not in html


def test_render_tree_bounds_a_deep_acyclic_chain(app):
    """Una cadena profunda se corta sin RecursionError ni diagnóstico de ciclo."""
    nodes = [
        {
            "id": f"N{index}",
            "code": f"N{index}",
            "name": f"Nivel {index}",
            "parent": None if index == 0 else f"N{index - 1}",
            "url": f"/n{index}",
            "badges": [],
        }
        for index in range(30)
    ]
    html = _render(app, roots=[nodes[0]], all_nodes=nodes, max_depth=5)
    assert "Nivel 0" in html
    assert "Nivel 5" in html
    assert "Profundidad m\u00e1xima alcanzada" in html
    assert "Ciclo jerárquico" not in html
    assert "RecursionError" not in html


def test_render_tree_keeps_cycle_diagnostic_beside_depth_limit(app):
    """Un ciclo independiente conserva su diagnóstico junto a una rama truncada."""
    chain = [
        {
            "id": f"N{index}",
            "code": f"N{index}",
            "name": f"Nivel {index}",
            "parent": None if index == 0 else f"N{index - 1}",
            "url": f"/n{index}",
            "badges": [],
        }
        for index in range(8)
    ]
    cycle_a = {"id": "A", "code": "A", "name": "Ciclo A", "parent": "B", "url": "/a", "badges": []}
    cycle_b = {"id": "B", "code": "B", "name": "Ciclo B", "parent": "A", "url": "/b", "badges": []}

    html = _render(app, roots=[chain[0]], all_nodes=[*chain, cycle_a, cycle_b], max_depth=3)

    assert "Nivel 3" in html
    assert "Profundidad m\u00e1xima alcanzada" in html
    assert "Ciclo A" in html or "Ciclo B" in html
    assert "Ciclo jer\u00e1rquico" in html


def test_render_tree_reports_invalid_node_without_interrupting(app):
    """Una entrada sin identificador no impide renderizar el resto del listado."""
    root = {"id": "R", "code": "R", "name": "Raíz", "parent": None, "url": "/r", "badges": []}
    child = {"id": "C", "code": "C", "name": "Hijo", "parent": "R", "url": "/c", "badges": []}
    corrupt = {"code": "SIN-ID", "name": "Nodo corrupto", "parent": "R", "url": "/x", "badges": []}
    html = _render(app, roots=[root], all_nodes=[root, child, corrupt])
    assert "Raíz" in html
    assert "Hijo" in html
    assert "sin identificador" in html


def test_render_tree_preserves_valid_hierarchy(app):
    """árbol válido conserva jerarquía y no muestra diagnósticos falsos."""
    root = {"id": "R", "code": "R", "name": "Raíz", "parent": None, "url": "/r", "badges": []}
    child = {"id": "C", "code": "C", "name": "Hijo", "parent": "R", "url": "/c", "badges": []}
    html = _render(app, roots=[root], all_nodes=[root, child])
    assert "Raíz" in html
    assert "Hijo" in html
    assert "Ciclo jerárquico" not in html
    assert "Padre no encontrado" not in html
