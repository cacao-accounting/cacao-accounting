# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2173: una carrera al crear lotes responde un conflicto controlado.

Dos solicitudes pueden validar el mismo par (item, lote) antes de insertar.
La restricción única evita el duplicado; la solicitud perdedora debe revertir
y devolver `InventoryServiceError`, no propagar `IntegrityError`.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

from cacao_accounting import create_app
from cacao_accounting.config import configuracion
from cacao_accounting.database import Batch, Currency, Entity, Item, Modules, UOM, User, database
from cacao_accounting.internal_control_service import audit_actor
from cacao_accounting.inventario import service
from cacao_accounting.inventario.service import BatchParams, InventoryServiceError, create_batch


def test_concurrent_batch_creation_returns_a_business_conflict(tmp_path, monkeypatch, request):
    """Solo un lote se crea y el perdedor no deja la sesión en error."""
    app = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'batch-race.sqlite'}",
            "SQLALCHEMY_ENGINE_OPTIONS": {"pool_size": 4, "max_overflow": 0},
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "WTF_CSRF_ENABLED": False,
            "TESTING": True,
            "MODO_ESCRITORIO": False,
        }
    )

    def dispose_database():
        """Release SQLite connections after worker threads finish."""
        with app.app_context():
            database.session.remove()
            database.engine.dispose()

    request.addfinalizer(dispose_database)
    suffix = uuid4().hex[:6]

    with app.app_context():
        database.create_all()
        database.session.add_all(
            [
                Modules(module="inventory", default=False, enabled=True),
                User(user=f"admin-{suffix}", name="Admin", password=b"unused", classification="admin", active=True),
                Currency(code="NIO", name="Córdoba", decimals=2, active=True, default=True),
                Entity(
                    code="alpha",
                    name="Alfa",
                    company_name=f"Compañía Alfa {suffix}",
                    tax_id=f"TAX-{suffix}",
                    currency="NIO",
                    enabled=True,
                    status="default",
                ),
                UOM(code="EA", name="Each", is_active=True),
            ]
        )
        database.session.flush()
        database.session.add(
            Item(
                code=f"ITEM-{suffix}",
                name="Artículo con lote",
                item_type="goods",
                is_stock_item=True,
                has_batch=True,
                default_uom="EA",
            )
        )
        database.session.commit()
        item_code = f"ITEM-{suffix}"
        actor_id = database.session.execute(database.select(User.id).filter_by(user=f"admin-{suffix}")).scalar_one()
        database.session.remove()

    barrier = Barrier(2, timeout=30)
    validate_batch_params = service.validate_batch_params

    def synchronized_validation(params):
        item = validate_batch_params(params)
        barrier.wait(timeout=10)
        return item

    monkeypatch.setattr(service, "validate_batch_params", synchronized_validation)

    def create() -> tuple[str, str | None, int | None]:
        with app.app_context(), audit_actor(str(actor_id), "Admin"):
            try:
                create_batch(BatchParams(item_code=item_code, batch_no="LOTE-RACE"))
                database.session.commit()
                return "created", None, None
            except InventoryServiceError as error:
                database.session.rollback()
                count_after_rollback = database.session.execute(
                    database.select(database.func.count())
                    .select_from(Batch)
                    .filter_by(item_code=item_code, batch_no="LOTE-RACE")
                ).scalar_one()
                return "rejected", str(error), count_after_rollback
            finally:
                database.session.remove()

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _: create(), range(2)))

    assert sorted(result[0] for result in results) == ["created", "rejected"]
    rejection = next(result for result in results if result[0] == "rejected")
    assert rejection[1] == f"El lote 'LOTE-RACE' ya existe para el item {item_code}."
    assert rejection[2] == 1

    with app.app_context():
        assert (
            database.session.execute(
                database.select(database.func.count()).select_from(Batch).filter_by(item_code=item_code)
            ).scalar_one()
            == 1
        )
