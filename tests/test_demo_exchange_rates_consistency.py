# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2170: el seed demo publica tasas triangulares coherentes."""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy.pool import StaticPool

from cacao_accounting import create_app
from cacao_accounting.config import configuracion
from cacao_accounting.datos.dev import tasas_de_cambio
from cacao_accounting.database import Currency, ExchangeRate, database


def test_seed_demo_publica_tasas_coherentes_en_la_misma_fecha() -> None:
    """El seed persiste los pares directos y triangulares con una sola fecha."""
    application = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
            "SQLALCHEMY_ENGINE_OPTIONS": {
                "poolclass": StaticPool,
                "connect_args": {"check_same_thread": False},
            },
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "WTF_CSRF_ENABLED": False,
            "TESTING": True,
            "MODO_ESCRITORIO": False,
        }
    )
    try:
        with application.app_context():
            database.create_all()
            database.session.add_all(
                [
                    Currency(code="NIO", name="Córdoba", decimals=2, active=True, default=True),
                    Currency(code="USD", name="Dólar", decimals=2, active=True),
                    Currency(code="EUR", name="Euro", decimals=2, active=True),
                ]
            )
            database.session.commit()

            tasas_de_cambio()

            tasas = database.session.execute(database.select(ExchangeRate)).scalars().all()
            assert {(tasa.origin, tasa.destination) for tasa in tasas} == {
                ("USD", "NIO"),
                ("EUR", "NIO"),
                ("USD", "EUR"),
            }
            por_par = {(tasa.origin, tasa.destination): tasa for tasa in tasas}
            usd_nio = Decimal(str(por_par[("USD", "NIO")].rate))
            eur_nio = Decimal(str(por_par[("EUR", "NIO")].rate))
            usd_eur = Decimal(str(por_par[("USD", "EUR")].rate))

            # 36.6243 NIO/USD ÷ 40.1234 NIO/EUR = 0.912791538 EUR/USD,
            # cuantizado a nueve decimales conforme a la precisión persistida.
            assert usd_nio == Decimal("36.6243")
            assert eur_nio == Decimal("40.1234")
            assert usd_eur == Decimal("0.912791538")
            assert abs(usd_eur * eur_nio - usd_nio) < Decimal("0.00000001")
            assert len({tasa.date for tasa in tasas}) == 1
    finally:
        with application.app_context():
            database.session.remove()
            database.engine.dispose()
