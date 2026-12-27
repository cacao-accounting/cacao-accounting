# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1146: la reconstrucción AR/AP conserva el número documental.

El open item canónico debe exponer ``document_no`` y la búsqueda de
referencias del diario debe resolverlo también desde el ledger.
"""

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from cacao_accounting.contabilidad.arap_allocation import list_open_items
from cacao_accounting.contabilidad.journal_service import JournalValidationError, create_journal_draft
from cacao_accounting.database import (
    ARAPLedgerEntry,
    ARAPOpenItem as ARAPOpenItemModel,
    Accounts,
    ComprobanteContable,
    Party,
    User,
    database,
)

FECHA = date(2026, 5, 15)


def _seed_open_item(document_id: str, document_no: str | None, amount: Decimal = Decimal("100")) -> str:
    """Crea una apertura AR canónica sin fila en el cache de open items."""
    party_id = str(database.session.execute(select(Party.id).filter_by(code="CLI001")).scalar_one())
    database.session.add(
        ARAPLedgerEntry(
            company="cacao",
            ledger_type="AR",
            party_type="customer",
            party_id=party_id,
            document_type="sales_invoice",
            document_id=document_id,
            document_no=document_no,
            posting_date=FECHA,
            event_type="opening",
            currency="NIO",
            document_amount=amount,
        )
    )
    database.session.flush()
    return party_id


def _admin_id() -> str:
    """Devuelve el administrador del escenario aislado."""
    return str(database.session.execute(select(User.id).where(User.user == "admin")).scalar_one())


def _journal_payload(reference: str, reference_name: str) -> dict[str, object]:
    """Prepara un diario balanceado que acredita una factura AR existente."""
    return {
        "company": "cacao",
        "posting_date": "2026-05-20",
        "books": ["DEFAULT_BOOK"],
        "reference": reference,
        "transaction_currency": "NIO",
        "base_currency": "NIO",
        "lines": [
            {"order": 1, "account": "1101", "debit": "100", "credit": ""},
            {
                "order": 2,
                "account": "1105",
                "debit": "",
                "credit": "100",
                "party_type": "customer",
                "party": "CLI001",
                "reference_type": "sales_invoice",
                "reference_name": reference_name,
            },
        ],
    }


def test_list_open_items_conserva_el_numero_documental(entorno_contable_aislado):
    """El DTO reconstruido desde el ledger publica el número visible."""
    app = entorno_contable_aislado.app
    with app.app_context():
        party_id = _seed_open_item("INV-ID-1146", "FAC-2026-001")
        database.session.commit()

        items = [
            item
            for item in list_open_items(company="cacao", party_type="customer", party_id=party_id)
            if item.document_id == "INV-ID-1146"
        ]

        assert len(items) == 1
        assert items[0].document_no == "FAC-2026-001"
        assert items[0].outstanding == Decimal("100")


def test_list_open_items_resuelve_linea_desde_proyeccion(entorno_contable_aislado):
    """El join de la proyección conserva el número de línea sin correlación agrupada."""
    with entorno_contable_aislado.app.app_context():
        document_id = "INV-LINE-NO-2838"
        party_id = _seed_open_item(document_id, "FAC-LINE-NO-2838")
        account_id = str(database.session.execute(select(Accounts.id).where(Accounts.code == "1105")).scalar_one())
        database.session.add(
            ARAPOpenItemModel(
                company="cacao",
                ledger_type="AR",
                party_type="customer",
                party_id=party_id,
                account_id=account_id,
                document_type="sales_invoice",
                document_id=document_id,
                document_no="FAC-LINE-NO-2838",
                economic_line_id=document_id,
                line_number=7,
                posting_date=FECHA,
                currency="NIO",
                original_amount=Decimal("100"),
                unallocated_amount=Decimal("100"),
                direction="debit",
            )
        )
        database.session.flush()

        item = next(
            row
            for row in list_open_items(company="cacao", party_type="customer", party_id=party_id)
            if row.document_id == document_id
        )

        assert (item.economic_line_id, item.line_number) == (document_id, 7)


def test_list_open_items_conserva_fecha_de_apertura_tras_aplicacion(entorno_contable_aislado):
    """Una aplicación posterior reduce el pendiente sin cambiar la fecha original."""
    with entorno_contable_aislado.app.app_context():
        party_id = _seed_open_item("INV-FECHA-2838", "FAC-FECHA-2838")
        database.session.add(
            ARAPLedgerEntry(
                company="cacao",
                ledger_type="AR",
                party_type="customer",
                party_id=party_id,
                document_type="sales_invoice",
                document_id="INV-FECHA-2838",
                economic_line_id="INV-FECHA-2838",
                posting_date=date(2026, 6, 1),
                event_type="allocation",
                currency="NIO",
                document_amount=Decimal("-40"),
            )
        )
        database.session.flush()

        before = list_open_items(company="cacao", party_type="customer", party_id=party_id, as_of_date=FECHA)
        after = list_open_items(company="cacao", party_type="customer", party_id=party_id, as_of_date=date(2026, 6, 1))
        before_item = next(item for item in before if item.document_id == "INV-FECHA-2838")
        after_item = next(item for item in after if item.document_id == "INV-FECHA-2838")

        assert (before_item.posting_date, before_item.outstanding) == (FECHA, Decimal("100"))
        assert (after_item.posting_date, after_item.outstanding) == (FECHA, Decimal("60"))
        assert len([item for item in after if item.document_id == "INV-FECHA-2838"]) == 1


@pytest.mark.parametrize("reference_name", ["FAC-2026-001", "INV-ID-1146"])
def test_borrador_de_diario_acepta_referencia_resuelta_desde_el_ledger(entorno_contable_aislado, reference_name):
    """El flujo público valida el número visible o ID al reconstruir desde ledger."""
    app = entorno_contable_aislado.app
    with app.app_context():
        _seed_open_item("INV-ID-1146", "FAC-2026-001")
        database.session.commit()
        reference = f"REF-{reference_name}"
        draft = create_journal_draft(_journal_payload(reference, reference_name), user_id=_admin_id(), assign_identifier=False)

        stored = database.session.execute(
            select(ComprobanteContable).where(ComprobanteContable.reference == reference)
        ).scalar_one()
        assert stored.id == draft.id
        assert stored.status == "draft"


def test_borrador_rechaza_referencia_ausente_sin_persistir(entorno_contable_aislado):
    """Una referencia sin saldo abierto no deja un borrador incompleto."""
    app = entorno_contable_aislado.app
    with app.app_context():
        _seed_open_item("INV-ID-1146", "FAC-2026-001")
        database.session.commit()
        reference = "REF-FAC-OTRA"

        with pytest.raises(JournalValidationError, match="saldo abierto único"):
            create_journal_draft(_journal_payload(reference, "FAC-OTRA"), user_id=_admin_id(), assign_identifier=False)

        assert (
            database.session.execute(
                select(ComprobanteContable).where(ComprobanteContable.reference == reference)
            ).scalar_one_or_none()
            is None
        )


def test_list_open_items_tolera_documento_sin_numero(entorno_contable_aislado):
    """Un documento legacy sin número no inventa una referencia."""
    app = entorno_contable_aislado.app
    with app.app_context():
        party_id = _seed_open_item("INV-ID-SIN-NUMERO", None)
        database.session.commit()

        items = [
            item
            for item in list_open_items(company="cacao", party_type="customer", party_id=party_id)
            if item.document_id == "INV-ID-SIN-NUMERO"
        ]

        assert len(items) == 1
        assert items[0].document_no is None
