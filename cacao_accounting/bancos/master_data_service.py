# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Operaciones de catálogos de tesorería sin dependencia del transporte."""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
from typing import Any

from cacao_accounting.audit_trail_service import log_create, log_create_snapshot, log_update
from cacao_accounting.database import Bank, BankAccount, PettyCashAccount, database
from cacao_accounting.i18n import _
from cacao_accounting.master_data_authorization import require_master_action, require_master_company_action
from cacao_accounting.numbers import coerce_decimal


def _snapshot(record: Any) -> dict[str, Any]:
    """Captura las columnas persistentes de un registro para auditoría."""
    return {column.name: getattr(record, column.name) for column in record.__table__.columns}


def _validate_bank_values(values: Mapping[str, Any], *, creating: bool) -> None:
    """Aplica las restricciones del formulario al consumidor interno."""
    if creating or "name" in values:
        name = values.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ValueError(_("Este campo es obligatorio."))
    if "swift_code" in values:
        swift_code = values["swift_code"]
        if swift_code is not None and (not isinstance(swift_code, str) or (swift_code.strip() and len(swift_code) > 20)):
            raise ValueError(_("El código SWIFT no puede superar los 20 caracteres."))
    if "is_active" in values and not isinstance(values["is_active"], bool):
        raise ValueError(_("El campo %(field)s debe ser un valor booleano válido.") % {"field": "is_active"})


def create_bank(values: Mapping[str, Any]) -> Bank:
    """Crea un banco y su auditoría en la transacción del llamador."""
    require_master_action("cash", "crear")
    _validate_bank_values(values, creating=True)
    bank = Bank(name=values["name"], swift_code=values.get("swift_code"))
    database.session.add(bank)
    database.session.flush()
    log_create(bank)
    return bank


def update_bank(bank: Bank, values: Mapping[str, Any]) -> Bank:
    """Actualiza solo los campos presentes y conserva el resto."""
    require_master_action("cash", "editar")
    _validate_bank_values(values, creating=False)
    before = {"name": bank.name, "swift_code": bank.swift_code, "is_active": bank.is_active}
    if "name" in values:
        bank.name = values["name"]
    if "swift_code" in values:
        bank.swift_code = values["swift_code"] or None
    if "is_active" in values:
        bank.is_active = values["is_active"]
    after = {"name": bank.name, "swift_code": bank.swift_code, "is_active": bank.is_active}
    log_update(bank, before=before, after=after)
    return bank


def _text(values: Mapping[str, Any], field: str, *, max_length: int | None = None) -> str | None:
    """Normaliza un texto opcional validando la longitud máxima del formulario."""
    raw = values.get(field)
    value = str(raw).strip() if raw is not None else ""
    if max_length is not None and len(value) > max_length:
        labels = {
            "account_name": _("El nombre de la cuenta no puede superar los 150 caracteres."),
            "account_no": _("El número de cuenta no puede superar los 50 caracteres."),
            "iban": _("El IBAN no puede superar los 50 caracteres."),
        }
        raise ValueError(labels[field])
    return value or None


def create_bank_account(values: Mapping[str, Any]) -> BankAccount:
    """Crea una cuenta bancaria o caja con referencias y numeración validadas."""
    from cacao_accounting.bancos.services import (
        _ensure_bank_account_counter_mapping,
        _ensure_bank_account_numbering_config,
        _validate_bank_account_numbering_defaults,
        _validate_bank_account_references,
    )
    from cacao_accounting.database import BankAccountNumberingConfig
    from cacao_accounting.document_identifiers import IdentifierConfigurationError

    require_master_action("cash", "crear")
    company = _text(values, "company")
    if not company:
        raise ValueError(_("Este campo es obligatorio."))
    require_master_company_action("cash", "crear", [company])
    account_name = _text(values, "account_name", max_length=150)
    if not account_name:
        raise ValueError(_("Este campo es obligatorio."))
    account_no = _text(values, "account_no", max_length=50)
    iban = _text(values, "iban", max_length=50)
    account_kind = _text(values, "account_kind") or "bank"
    bank_id = _text(values, "bank_id")
    currency = _text(values, "currency")
    gl_account_id = _text(values, "gl_account_id")
    naming_series_id = _text(values, "default_naming_series_id")
    external_counter_id = _text(values, "default_external_counter_id")
    try:
        _validate_bank_account_references(
            company=company,
            bank_id=bank_id,
            currency=currency,
            gl_account_id=gl_account_id,
            account_kind=account_kind,
        )
        naming_series_id, external_counter_id = _validate_bank_account_numbering_defaults(
            company=company,
            naming_series_id=naming_series_id,
            external_counter_id=external_counter_id,
        )
    except IdentifierConfigurationError as exc:
        raise ValueError(str(exc)) from exc
    account = BankAccount(
        bank_id=bank_id,
        company=company,
        account_kind=account_kind,
        account_name=account_name,
        account_no=account_no,
        iban=iban,
        currency=currency,
        gl_account_id=gl_account_id,
        default_naming_series_id=naming_series_id,
        default_external_counter_id=external_counter_id,
    )
    database.session.add(account)
    database.session.flush()
    _ensure_bank_account_counter_mapping(account)
    _ensure_bank_account_numbering_config(account)
    database.session.flush()
    snapshot = _snapshot(account)
    configs = database.session.execute(
        database.select(BankAccountNumberingConfig)
        .filter_by(bank_account_id=account.id)
        .order_by(BankAccountNumberingConfig.payment_type)
    ).scalars()
    snapshot["numbering_configs"] = [_snapshot(config) for config in configs]
    log_create_snapshot(account, snapshot)
    return account


def save_bank_account_numbering_configs(
    bank_account: BankAccount,
    configs: list[dict[str, Any]] | None,
) -> dict[str, str]:
    """Guarda la configuración de numeración bancaria sin confirmar la transacción."""
    from cacao_accounting.bancos.services import (
        _get_or_create_numbering_config,
        _validate_numbering_config_entry,
    )
    from cacao_accounting.database import BankAccountNumberingConfig

    require_master_action("cash", "editar")
    require_master_company_action("cash", "editar", [str(bank_account.company)])
    if not configs or not isinstance(configs, list):
        return {"status": "ok"}
    before_models = list(
        database.session.execute(
            database.select(BankAccountNumberingConfig).filter_by(bank_account_id=bank_account.id)
        ).scalars()
    )
    before = _snapshot(bank_account)
    before["numbering_configs"] = [_snapshot(config) for config in before_models]
    validated = []
    for entry in configs:
        result = _validate_numbering_config_entry(bank_account, entry)
        if result is not None:
            validated.append(result)
    for entry, naming_series_id, external_counter_id in validated:
        payment_type = entry["payment_type"]
        config = _get_or_create_numbering_config(bank_account.id, payment_type)
        config.naming_series_id = naming_series_id
        config.use_external_counter = bool(entry.get("use_external_counter"))
        config.external_counter_id = external_counter_id if config.use_external_counter else None
    database.session.flush()
    after_models = list(
        database.session.execute(
            database.select(BankAccountNumberingConfig).filter_by(bank_account_id=bank_account.id)
        ).scalars()
    )
    after = _snapshot(bank_account)
    after["numbering_configs"] = [_snapshot(config) for config in after_models]
    log_update(bank_account, before=before, after=after)
    return {"status": "ok"}


def _money(values: Mapping[str, Any], field: str) -> Decimal:
    """Convierte un importe de caja chica con los mismos defaults que la vista."""
    raw = values.get(field)
    text = str(raw) if raw not in (None, "") else "0"
    return coerce_decimal(text, field)


def _flag(values: Mapping[str, Any], field: str, *, default: bool) -> bool:
    """Acepta booleanos del API y las convenciones de checkbox del formulario."""
    if field not in values:
        return default
    value = values.get(field)
    if isinstance(value, bool):
        return value
    if value is None:
        return default if field == "is_active" else False
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def create_petty_cash_fund(values: Mapping[str, Any]) -> PettyCashAccount:
    """Crea una caja chica autorizada y auditada sin confirmar la transacción."""
    from cacao_accounting.bancos.services import create_petty_cash_account

    require_master_action("cash", "crear")
    company = _text(values, "company")
    if not company:
        raise ValueError(_("Seleccione una compañía."))
    require_master_company_action("cash", "crear", [company])
    fund = create_petty_cash_account(
        company=company,
        account_id=_text(values, "account_id") or "",
        name=str(values.get("name") or ""),
        currency=_text(values, "currency"),
        custodian_id=_text(values, "custodian_id"),
        float_amount=_money(values, "float_amount"),
        overdraft_limit=_money(values, "overdraft_limit"),
        is_default=_flag(values, "is_default", default=False),
        is_active=_flag(values, "is_active", default=True),
        notes=_text(values, "notes"),
        _commit=False,
    )
    log_create(fund)
    return fund


def update_petty_cash_fund(
    petty_cash: PettyCashAccount,
    values: Mapping[str, Any],
) -> PettyCashAccount:
    """Edita una caja chica conservando los campos omitidos en edición parcial."""
    from cacao_accounting.bancos.services import update_petty_cash_account
    from cacao_accounting.internal_control_service import current_audit_actor

    require_master_action("cash", "editar")
    require_master_company_action("cash", "editar", [str(petty_cash.company)])
    before = _snapshot(petty_cash)
    actor_id, _actor_name = current_audit_actor()
    kwargs: dict[str, Any] = {}
    if "name" in values:
        kwargs["name"] = values.get("name")
    if "account_id" in values:
        kwargs["account_id"] = _text(values, "account_id")
    if "currency" in values:
        kwargs["currency"] = _text(values, "currency")
    if "custodian_id" in values:
        kwargs["custodian_id"] = _text(values, "custodian_id")
    if "float_amount" in values:
        kwargs["float_amount"] = _money(values, "float_amount") if values.get("float_amount") not in (None, "") else None
    if "overdraft_limit" in values:
        kwargs["overdraft_limit"] = (
            _money(values, "overdraft_limit") if values.get("overdraft_limit") not in (None, "") else None
        )
    if "notes" in values:
        kwargs["notes"] = _text(values, "notes")
    updated = update_petty_cash_account(petty_cash, actor_id=actor_id, _commit=False, **kwargs)
    log_update(updated, before=before, after=_snapshot(updated))
    return updated


def set_petty_cash_fund_default(petty_cash: PettyCashAccount) -> PettyCashAccount:
    """Marca una caja chica como predeterminada con autorización y auditoría."""
    from cacao_accounting.bancos.services import set_petty_cash_default

    require_master_action("cash", "editar")
    require_master_company_action("cash", "editar", [str(petty_cash.company)])
    before = _snapshot(petty_cash)
    set_petty_cash_default(petty_cash, _commit=False)
    log_update(petty_cash, before=before, after=_snapshot(petty_cash))
    return petty_cash


def toggle_petty_cash_fund(petty_cash: PettyCashAccount) -> PettyCashAccount:
    """Cambia el estado de una caja chica con autorización y auditoría."""
    from cacao_accounting.bancos.services import toggle_petty_cash_active

    require_master_action("cash", "editar")
    require_master_company_action("cash", "editar", [str(petty_cash.company)])
    before = _snapshot(petty_cash)
    toggle_petty_cash_active(petty_cash, _commit=False)
    log_update(petty_cash, before=before, after=_snapshot(petty_cash))
    return petty_cash
