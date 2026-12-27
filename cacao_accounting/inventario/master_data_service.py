# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Operaciones de maestros de inventario independientes del transporte."""

from cacao_accounting.audit_trail_service import log_create, log_create_snapshot
from cacao_accounting.database import Accounts, Entity, UOM, Warehouse, WarehouseCompanyAccount, database
from cacao_accounting.i18n import _
from cacao_accounting.master_data_authorization import require_master_action, require_master_company_action


def create_uom(code: str, name: str) -> UOM:
    """Crea una unidad de medida sin confirmar la transacción del llamador."""
    require_master_action("inventory", "crear")
    if not isinstance(code, str) or not code.strip() or not isinstance(name, str) or not name.strip():
        raise ValueError(_("Este campo es obligatorio."))
    uom = UOM(code=code, name=name)
    database.session.add(uom)
    database.session.flush()
    log_create(uom)
    return uom


def _validate_warehouse_company_rows(rows: list[dict[str, str]]) -> None:
    """Valida la compañía y la cuenta de inventario de una bodega."""
    if not rows:
        raise ValueError(_("La bodega requiere al menos una configuración por compañía."))
    if len(rows) > 1:
        raise ValueError(_("El modelo actual permite una sola compañía por bodega."))
    for row in rows:
        company = row.get("company", "")
        if database.session.execute(database.select(Entity).filter_by(code=company)).scalar_one_or_none() is None:
            raise ValueError(_("La compañía seleccionada no existe."))
        account_id = row.get("inventory_account_id", "")
        if not account_id:
            raise ValueError(_("La cuenta de inventario es obligatoria para la configuración de la bodega."))
        account = database.session.get(Accounts, account_id)
        if account is None or account.entity != company:
            raise ValueError(_("La cuenta de inventario debe pertenecer a la compañía seleccionada."))
        if (account.account_type or "").strip().lower() != "inventory":
            raise ValueError(_("La cuenta seleccionada debe ser de tipo inventario."))
        if not account.active or not account.enabled or account.group:
            raise ValueError(_("La cuenta de inventario debe estar activa, habilitada y ser una cuenta hoja."))


def create_warehouse(code: str, name: str, company_rows: list[dict[str, str]]) -> Warehouse:
    """Crea la bodega y su configuración sin confirmar la transacción."""
    require_master_action("inventory", "crear")
    if not isinstance(code, str) or not code.strip() or not isinstance(name, str) or not name.strip():
        raise ValueError(_("Este campo es obligatorio."))
    _validate_warehouse_company_rows(company_rows)
    require_master_company_action("inventory", "crear", [row["company"] for row in company_rows])
    warehouse = Warehouse(code=code, name=name, company=company_rows[0]["company"])
    database.session.add(warehouse)
    database.session.flush()
    for row in company_rows:
        database.session.add(
            WarehouseCompanyAccount(
                warehouse_code=warehouse.code,
                company=row["company"],
                inventory_account_id=row["inventory_account_id"] or None,
                is_active=True,
            )
        )
    database.session.flush()
    snapshot = {column.name: getattr(warehouse, column.name) for column in warehouse.__table__.columns}
    accounts = database.session.execute(
        database.select(WarehouseCompanyAccount).filter_by(warehouse_code=warehouse.code)
    ).scalars()
    snapshot["company_settings"] = [
        {column.name: getattr(account, column.name) for column in WarehouseCompanyAccount.__table__.columns}
        for account in accounts
    ]
    log_create_snapshot(warehouse, snapshot)
    return warehouse
