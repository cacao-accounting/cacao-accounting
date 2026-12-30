"""Verify the columns fetched by the read-only master discovery contracts."""

from flask import Flask
from flask_babel import Babel
from sqlalchemy import event

from cacao_accounting.database import Currency, Entity, Item, Modules, UOM, database
from cacao_accounting.query_tools import QueryContext, load_query_tools, registry


def test_master_queries_project_only_public_fields():
    """Inspect actual cursor columns, including joins, permission checks and counts."""
    app = Flask(__name__)
    Babel(app)
    app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///:memory:"
    database.init_app(app)
    load_query_tools()
    with app.app_context():
        database.create_all()
        database.session.add(Currency(code="NIO", name="Córdoba", active=True))
        database.session.add(UOM(code="UND", name="Unidad", is_active=True))
        database.session.flush()
        database.session.add(Entity(code="A", company_name="A", tax_id="A", currency="NIO", enabled=True))
        for module in ("inventory", "accounting", "cash"):
            database.session.add(Modules(module=module, default=False, enabled=True))
        for code in ("IT1", "IT2"):
            database.session.add(
                Item(code=code, name=code, description="private", default_uom="UND", item_type="goods", is_active=True)
            )
        database.session.commit()
        calls = []

        @event.listens_for(database.engine, "after_cursor_execute")
        def capture(_connection, cursor, _sql, _params, _context, _many):
            """Collect only the names of selected columns."""
            if cursor.description:
                calls.append([field[0] for field in cursor.description])

        for name, columns in {
            "items.search": "id code name item_type is_stock_item",
            "parties.search": "id code name is_customer is_supplier",
            "accounts.search": "id code name classification type_ account_type group parent currency active",
            "accounting_periods.list": "id name status is_closed start end fiscal_year_id",
            "warehouses.list": "id code name company",
            "bank_accounts.search": "id account_name account_no currency",
            "currencies.list": "code name decimals default",
            "cost_centers.list": "id code name",
            "dimensions.list": "id name",
            "dimension_values.search": "id dimension_type_id value",
            "ledgers.list": "id code name currency",
            "uoms.list": "id code name",
            "companies.list": "code company_name name tax_id currency country entity_type enabled",
        }.items():
            tool = registry.get(name)
            context = QueryContext(
                user_id="test", company_ids=["A"], permissions={tool.required_permission}, is_service_principal=True
            )
            params = {"company_id": "A"} if tool.needs_company else {}
            if name == "dimension_values.search":
                params["dimension_type_id"] = "dim"
            calls.clear()
            result = tool.handler(context=context, page_size=1, **params)
            assert calls[-1] == columns.split(), name
            assert len(calls[-2]) == 1, name
            if tool.needs_company:
                assert calls[:-2] == [["id", "enabled"], ["enabled"]], name
            if name == "items.search":
                assert result["total_items"] == 2
                assert result["items"][0]["code"] == "IT1"
