# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Validaciones reutilizables para el uso operativo de monedas.

Refs: #758

Este modulo concentra reglas de activacion y consistencia entre monedas.
La primitiva ``validate_active_currency`` exige que una moneda exista y
este activa antes de usarse en un par de conversion.
"""

from __future__ import annotations

from dataclasses import dataclass

from cacao_accounting.database import Book, Currency, Entity, database
from cacao_accounting.default_scope import lock_default_scope
from cacao_accounting.numbers import MAX_CURRENCY_DECIMALS


from cacao_accounting.i18n import _


class CurrencyGuardError(ValueError):
    """Error de negocio al validar una moneda."""


@dataclass(frozen=True)
class CurrencyGuard:
    """Centraliza reglas de activacion y uso de monedas."""

    @staticmethod
    def _validated_decimals(decimals: int | None, *, default: int | None = None) -> int:
        """Require a configured integer precision within the supported range."""
        value = default if decimals is None else decimals
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= MAX_CURRENCY_DECIMALS:
            raise CurrencyGuardError(_("La precisión decimal debe ser un entero entre 0 y 8."))
        return value

    def get_currency(self, code: str | None) -> Currency:
        """Devuelve una moneda existente o falla con mensaje de negocio."""
        if not code:
            raise CurrencyGuardError(_("La moneda es obligatoria."))
        currency = database.session.execute(database.select(Currency).filter_by(code=code)).scalar_one_or_none()
        if currency is None:
            raise CurrencyGuardError(_("La moneda indicada no existe."))
        return currency

    def validate_active_currency(self, code: str | None, message: str | None = None) -> Currency:
        """Valida que una moneda exista y este activa."""
        currency = self.get_currency(code)
        if not bool(currency.active):
            raise CurrencyGuardError(message or "La moneda indicada esta inactiva.")
        return currency

    def assert_can_deactivate(self, currency: Currency) -> None:
        """Evita desactivar monedas criticas para companias o libros activos."""
        if bool(currency.default):
            raise CurrencyGuardError(_("No se puede deshabilitar la moneda predeterminada del sistema."))
        active_company = database.session.execute(
            database.select(Entity).filter(Entity.currency == currency.code, Entity.enabled.is_(True)).limit(1)
        ).scalar_one_or_none()
        if active_company is not None:
            raise CurrencyGuardError(_("No se puede deshabilitar la moneda porque esta en uso por una compañía activa."))
        active_book = database.session.execute(
            database.select(Book).filter(Book.currency == currency.code, Book.status == "activo").limit(1)
        ).scalar_one_or_none()
        if active_book is not None:
            raise CurrencyGuardError(_("No se puede deshabilitar la moneda porque esta en uso por un libro contable activo."))

    def _clear_other_defaults(self, code: str) -> None:
        """Retira el indicador predeterminado de las demás monedas."""
        current_defaults = database.session.execute(
            database.select(Currency).filter(Currency.code != code, Currency.default.is_(True)).with_for_update()
        ).scalars()
        for current_default in current_defaults:
            current_default.default = False

    def apply_currency_create(self, currency: Currency, *, active: bool, default: bool) -> None:
        """Aplica reglas de alta y garantiza una única moneda predeterminada."""
        currency.decimals = self._validated_decimals(currency.decimals, default=2)
        if default and not active:
            raise CurrencyGuardError(_("La moneda predeterminada del sistema debe permanecer activa."))
        if default:
            lock_default_scope("currency_default")
            self._clear_other_defaults(currency.code)
        currency.active = active
        currency.default = default

    def apply_currency_edit(self, currency: Currency, *, active: bool, default: bool) -> None:
        """Aplica cambios de una moneda preservando reglas de negocio."""
        if default and not active:
            raise CurrencyGuardError(_("La moneda predeterminada del sistema debe permanecer activa."))
        currency.decimals = self._validated_decimals(currency.decimals)
        if not active:
            self.assert_can_deactivate(currency)
        if default:
            lock_default_scope("currency_default")
            self._clear_other_defaults(currency.code)
        currency.active = active
        currency.default = default

    def validate_company_functional_currency(self, company_code: str | None) -> Currency:
        """Valida la moneda funcional activa de una compania."""
        if not company_code:
            raise CurrencyGuardError(_("La compañía es obligatoria."))
        company = database.session.execute(database.select(Entity).filter_by(code=company_code)).scalar_one_or_none()
        if company is None or company.enabled is False:
            raise CurrencyGuardError(_("La compañía indicada no existe o esta inactiva."))
        return self.validate_active_currency(
            company.currency,
            "La moneda funcional de la compania debe existir y estar activa.",
        )
