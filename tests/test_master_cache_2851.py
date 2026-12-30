"""Consultas de maestros con Redis opcional y permisos vigentes."""

import os
from dataclasses import replace

import pytest
from flask import Flask
from flask_babel import Babel
from sqlalchemy import event

from cacao_accounting.cache import cache, init_cache
from cacao_accounting.database import Currency, Entity, Modules, database
from cacao_accounting.query_tools import QueryContext, load_query_tools, registry
from cacao_accounting.query_tools.errors import QueryToolError


@pytest.fixture
def catalog(tmp_path):
    """Crea una compañía temporal y observa las lecturas del catálogo."""
    app = Flask(__name__)
    Babel(app)
    app.config.update(SQLALCHEMY_DATABASE_URI=f"sqlite:///{tmp_path / 'db'}", MODO_ESCRITORIO=False)
    database.init_app(app)
    load_query_tools()
    with app.app_context():
        database.create_all()
        database.session.add(Modules(module="accounting", default=False, enabled=True))
        currency = Currency(code="NIO", name="Córdoba", active=True)
        database.session.add(currency)
        database.session.flush()
        database.session.add(Entity(code="A", company_name="A", tax_id="A", currency="NIO", enabled=True))
        database.session.commit()
        calls = []

        @event.listens_for(database.engine, "after_cursor_execute")
        def capture(_connection, cursor, _sql, _params, _context, _many):
            """Cuenta las proyecciones de moneda sin contar controles de autorización."""
            if cursor.description and cursor.description[0][0] == "code":
                calls.append(1)

        tool = registry.get("currencies.list")
        principal = QueryContext(
            user_id="reader", company_ids=["A"], permissions={tool.required_permission}, is_service_principal=True
        )

        def query(context=principal):
            """Ejecuta la herramienta registrada."""
            return tool.handler(context=context, company_id="A")["items"][0]["name"]

        yield app, query, currency, calls, principal
        database.session.remove()
        database.engine.dispose()


@pytest.mark.parametrize("desktop", [True, False])
def test_without_redis(catalog, desktop, monkeypatch):
    """La aplicación evita el backend compartido cuando opera localmente."""
    app, query, _, calls, _ = catalog
    app.config.update(MODO_ESCRITORIO=desktop, CACHE_REDIS_URL="redis://localhost" if desktop else None)
    init_cache(app)
    monkeypatch.setattr(cache, "get", lambda *_: pytest.fail("Acceso inesperado a Redis"))
    assert query() == query() == "Córdoba"
    assert len(calls) == 2


@pytest.mark.parametrize("real", [False, True])
def test_master_page_freshness(catalog, real, monkeypatch):
    """La caída de Redis, una reversión y un cambio de acceso preservan el aislamiento."""
    app, query, currency, calls, principal = catalog
    url = os.getenv("CACAO_TEST_MASTER_REDIS_URL")
    if real and not url:
        pytest.skip("Se requiere CACAO_TEST_MASTER_REDIS_URL para la integración con Redis")
    if real:
        app.config["CACHE_REDIS_URL"] = url
    init_cache(app)
    if not real:
        # Usa el backend local de Flask-Caching para simular el almacenamiento compartido.
        app.config.update(CACHE_TYPE="RedisCache", CACHE_REDIS_URL="redis://localhost")
    assert query() == query() == "Córdoba"
    assert len(calls) == 1
    assert query(replace(principal, user_id="other")) == "Córdoba"
    assert len(calls) == 2
    with pytest.raises(QueryToolError):
        query(replace(principal, permissions=set()))
    currency.name = "Temporal"
    database.session.flush()
    assert query() == "Temporal"
    database.session.rollback()
    assert query() == "Córdoba"

    def unavailable(*args, **kwargs):
        """Simula un fallo de transporte."""
        raise ConnectionError

    with monkeypatch.context() as patch:
        patch.setattr(cache, "get", unavailable)
        currency.name = "Actualizada"
        database.session.commit()
        assert query() == "Actualizada"
    with monkeypatch.context() as patch:
        patch.setattr(cache, "set", unavailable)
        assert query() == "Actualizada"
    assert query() == query() == "Actualizada"


def test_private_connector_cache_owns_its_pages(catalog, monkeypatch):
    """El conector con caché privada evita la segunda copia de las páginas."""
    app, query, _, calls, principal = catalog
    init_cache(app)
    app.config.update(CACHE_TYPE="RedisCache", CACHE_REDIS_URL="redis://localhost")
    app.extensions["mcp_private_cache"] = True
    monkeypatch.setattr(cache, "get", lambda *_: pytest.fail("Doble consulta a caché"))
    agent = replace(principal, source="mcp")
    assert query(agent) == query(agent) == "Córdoba"
    assert len(calls) == 2


def test_report_cache(catalog):
    """El informe compartido exige permisos y se invalida al confirmar cambios."""
    app, _, currency, _, principal = catalog
    url = os.getenv("CACAO_TEST_MASTER_REDIS_URL")
    if not url:
        pytest.skip("Se requiere Redis temporal")
    app.config.update(CACHE_REDIS_URL=url)
    init_cache(app)
    tool = registry.get("inventory.get_existence")
    database.session.add(Modules(module="inventory", default=False, enabled=True))
    database.session.commit()
    reader = replace(principal, permissions={tool.required_permission})
    reads = []

    @event.listens_for(database.engine, "after_cursor_execute")
    def capture(_conn, _cursor, sql, *_args):
        """Cuenta agregaciones del inventario."""
        if "sum(" in sql.lower():
            reads.append(sql)

    def query(context=reader, page=1):
        """Consulta una página mediante la herramienta pública."""
        return tool.handler(context=context, company_id="A", page=page)

    first = query()
    count = len(reads)
    assert count > 0
    assert query() == first
    assert len(reads) == count
    with pytest.raises(QueryToolError):
        query(replace(principal, permissions=set()))
    assert query(page=2)["page"]["number"] == 2
    assert len(reads) > count
    count = len(reads)
    currency.name = "Córdoba Nicaragüense"
    database.session.commit()
    query()
    assert len(reads) > count
