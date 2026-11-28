# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1774: reversar el gasto revierte también la capitalización del proyecto.

La capitalización automática excluía las entradas de reversión, por lo que el
activo del proyecto quedaba sobrestimado tras revertir el gasto. El servicio
ahora capitaliza la reversión invirtiendo las cuentas, solo si la fuente estaba
capitalizada, y de forma idempotente.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from cacao_accounting.contabilidad.journal_service import (
    create_journal_draft,
    duplicate_journal_as_reversal_draft,
    submit_journal,
)
from cacao_accounting.contabilidad.project_capitalization_service import ProjectCapitalizationService
from cacao_accounting.database import (
    AccountingPeriod,
    Accounts,
    ComprobanteContable,
    ComprobanteContableDetalle,
    CostCenter,
    FiscalYear,
    Project,
    User,
    database,
)

FECHA_REVERSION = date(2026, 6, 15)


def _preparar(app) -> dict[str, str]:
    """Crea proyecto capitalizable y el período de la reversión."""
    with app.app_context():
        actor = database.session.execute(select(User).where(User.user == "admin")).scalar_one()
        anio = database.session.execute(select(FiscalYear)).scalar_one()
        if database.session.get(AccountingPeriod, "P2026-06") is None:
            database.session.add(
                AccountingPeriod(
                    id="P2026-06",
                    name="Junio 2026",
                    entity="cacao",
                    fiscal_year_id=anio.id,
                    start=date(2026, 6, 1),
                    end=date(2026, 6, 30),
                    enabled=True,
                    is_closed=False,
                    status="activo",
                )
            )
        cuenta_cap = Accounts(
            entity="cacao",
            code="1201",
            name="Activo capitalizado 1774",
            classification="asset",
            account_type="fixed_asset",
            active=True,
            enabled=True,
            group=False,
        )
        centro = CostCenter(entity="cacao", code="CC1774", name="Centro 1774", active=True, enabled=True, group=False)
        database.session.add_all([cuenta_cap, centro])
        database.session.flush()
        database.session.add(
            Project(
                entity="cacao",
                code="CAP1774",
                name="Proyecto capitalizable 1774",
                enabled=True,
                capitalizable=True,
                capitalization_account_id=cuenta_cap.id,
            )
        )
        database.session.commit()
        return {"actor": str(actor.id)}


def _fuente(app, actor_id: str, referencia: str) -> str:
    """Crea y contabiliza un gasto de proyecto."""
    with app.app_context():
        diario = create_journal_draft(
            {
                "company": "cacao",
                "posting_date": "2026-05-15",
                "books": ["DEFAULT_BOOK"],
                "reference": referencia,
                "transaction_currency": "NIO",
                "base_currency": "NIO",
                "lines": [
                    {
                        "order": 1,
                        "account": "5201",
                        "debit": "100",
                        "credit": "",
                        "currency": "NIO",
                        "project": "CAP1774",
                        "cost_center": "CC1774",
                    },
                    {"order": 2, "account": "1101", "debit": "", "credit": "100", "currency": "NIO"},
                ],
            },
            user_id=actor_id,
            assign_identifier=False,
        )
        submit_journal(diario.id, user_id=actor_id)
        return str(diario.id)


def _saldos_capitalizacion(journal_id: str) -> dict[str, Decimal]:
    """Saldo por cuenta de un comprobante de capitalización."""
    saldos: dict[str, Decimal] = {}
    with database.session.no_autoflush:
        for linea in database.session.execute(
            select(ComprobanteContableDetalle).where(ComprobanteContableDetalle.transaction_id == journal_id)
        ).scalars():
            saldos[linea.account] = saldos.get(linea.account, Decimal("0")) + Decimal(str(linea.value))
    return saldos


def _capitalizaciones(app, origin_id: str) -> list[str]:
    """Comprobantes de capitalización vinculados a un origen."""
    with app.app_context():
        return [
            journal.id
            for journal in database.session.execute(
                select(ComprobanteContable).where(ComprobanteContable.capitalization_origin_id == origin_id)
            ).scalars()
        ]


def test_la_reversion_del_gasto_revierte_la_capitalizacion(entorno_contable_aislado):
    """La reversión genera el contra-comprobante y el activo neto vuelve a cero."""
    app = entorno_contable_aislado.app
    datos = _preparar(app)
    fuente_id = _fuente(app, datos["actor"], "CAP-1774")
    servicio = ProjectCapitalizationService()

    with app.app_context():
        exitos, errores = servicio.run_capitalization("cacao", "P2026-05", datos["actor"])
        assert (exitos, errores) == (1, [])
        original_id = _capitalizaciones(app, fuente_id)[0]
        assert _saldos_capitalizacion(original_id) == {"1201": Decimal("100"), "5201": Decimal("-100")}

        diario = database.session.get(ComprobanteContable, fuente_id)
        reversa = duplicate_journal_as_reversal_draft(fuente_id, datos["actor"], FECHA_REVERSION, "Reversión 1774")
        submit_journal(reversa.id, user_id=datos["actor"])
        assert database.session.get(ComprobanteContable, reversa.id).reversal_of == diario.id

        exitos, errores = servicio.run_capitalization("cacao", "P2026-06", datos["actor"])
        assert (exitos, errores) == (1, [])
        generadas = _capitalizaciones(app, reversa.id)
        assert len(generadas) == 1
        assert _saldos_capitalizacion(generadas[0]) == {"5201": Decimal("100"), "1201": Decimal("-100")}

        retenido = sum(sum(_saldos_capitalizacion(journal_id).values()) for journal_id in (original_id, generadas[0]))
        assert retenido == Decimal("0")

        exitos, errores = servicio.run_capitalization("cacao", "P2026-06", datos["actor"])
        assert (exitos, errores) == (0, [])
        assert _capitalizaciones(app, reversa.id) == generadas


def test_la_reversion_sin_capitalizacion_previa_no_crea_activo(entorno_contable_aislado):
    """Una reversa de un gasto no capitalizado no inventa un activo negativo."""
    app = entorno_contable_aislado.app
    datos = _preparar(app)
    fuente_id = _fuente(app, datos["actor"], "CAP-1774-NO")

    with app.app_context():
        reversa = duplicate_journal_as_reversal_draft(fuente_id, datos["actor"], FECHA_REVERSION, "Reversión 1774")
        submit_journal(reversa.id, user_id=datos["actor"])
        servicio = ProjectCapitalizationService()
        exitos, errores = servicio.run_capitalization("cacao", "P2026-06", datos["actor"])

        assert (exitos, errores) == (0, [])
        assert _capitalizaciones(app, reversa.id) == []


def test_las_entradas_de_reversion_quedan_disponibles_para_capitalizar(entorno_contable_aislado):
    """La consulta de elegibles ya no descarta las filas is_reversal."""
    app = entorno_contable_aislado.app
    datos = _preparar(app)
    fuente_id = _fuente(app, datos["actor"], "CAP-1774-Q")
    servicio = ProjectCapitalizationService()
    with app.app_context():
        servicio.run_capitalization("cacao", "P2026-05", datos["actor"])
        reversa = duplicate_journal_as_reversal_draft(fuente_id, datos["actor"], FECHA_REVERSION, "Reversión 1774")
        submit_journal(reversa.id, user_id=datos["actor"])
        entradas = [
            entry
            for entry in ProjectCapitalizationService._query_eligible_entries("cacao", "P2026-06")
            if entry.voucher_id == reversa.id
        ]
        assert entradas
        assert all(entry.is_reversal for entry in entradas)
