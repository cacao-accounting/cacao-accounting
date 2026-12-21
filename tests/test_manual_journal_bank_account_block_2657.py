# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2657: toda afectación a una cuenta bancaria pasa por el módulo de Bancos."""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest
from babel.messages.pofile import read_po
from sqlalchemy import select

from cacao_accounting.contabilidad.journal_service import (
    JOURNAL_STATUS_DRAFT,
    JournalValidationError,
    create_journal_draft,
    submit_journal,
)
from cacao_accounting.contabilidad.posting_service import PostingError
from cacao_accounting.database import Accounts, ComprobanteContable, GLEntry, User, database


def _payload(account: str, *, on_debit: bool) -> dict[str, object]:
    """Comprobante balanceado con la cuenta indicada en el cargo o en el abono."""
    bank_line = {"order": 1, "account": account, "debit": "100", "credit": ""}
    counterpart = {"order": 2, "account": "4101", "debit": "", "credit": "100"}
    if not on_debit:
        bank_line = {"order": 2, "account": account, "debit": "", "credit": "100"}
        counterpart = {"order": 1, "account": "4101", "debit": "100", "credit": ""}
    return {
        "company": "cacao",
        "posting_date": "2026-05-15",
        "reference": f"BANK-MANUAL-{uuid4().hex[:8]}",
        "transaction_currency": "NIO",
        "base_currency": "NIO",
        "exchange_rate": "1",
        "lines": [bank_line, counterpart],
    }


def _actor_id() -> str:
    """Usuario administrador del entorno contable."""
    return str(database.session.execute(select(User.id).where(User.user == "admin")).scalar_one())


@pytest.mark.parametrize("on_debit", [True, False])
def test_comprobante_manual_no_afecta_cuenta_bancaria(entorno_contable_aislado, on_debit):
    """El banco solo se mueve desde Bancos: el posteo se rechaza sin GL."""
    app = entorno_contable_aislado.app
    with app.app_context():
        actor_id = _actor_id()
        journal = create_journal_draft(_payload("1102", on_debit=on_debit), user_id=actor_id, assign_identifier=False)
        journal_id = journal.id

        with pytest.raises((JournalValidationError, PostingError), match="módulo de Bancos"):
            submit_journal(journal_id, user_id=actor_id)

        persisted = database.session.get(ComprobanteContable, journal_id)
        assert persisted is not None
        assert persisted.status == JOURNAL_STATUS_DRAFT
        assert database.session.execute(select(GLEntry).where(GLEntry.voucher_id == journal_id)).scalars().all() == []


def test_comprobante_manual_conserva_la_afectacion_a_caja(entorno_contable_aislado):
    """La restricción es específica del banco y no bloquea la caja."""
    app = entorno_contable_aislado.app
    with app.app_context():
        actor_id = _actor_id()
        journal = create_journal_draft(_payload("1101", on_debit=True), user_id=actor_id, assign_identifier=False)
        entries = submit_journal(journal.id, user_id=actor_id)
        cash = database.session.execute(select(Accounts).filter_by(entity="cacao", code="1101")).scalar_one()

        assert entries
        assert cash.id in {entry.account_id for entry in entries}


@pytest.mark.parametrize("on_debit", [True, False])
def test_comprobante_manual_no_afecta_cuenta_de_inventario(entorno_contable_aislado, on_debit):
    """#2715: el inventario solo se mueve desde su módulo, sin GL manual."""
    app = entorno_contable_aislado.app
    with app.app_context():
        account = Accounts(
            entity="cacao",
            code=f"INV-{uuid4().hex[:6]}",
            name="Inventario controlado",
            classification="asset",
            account_type="inventory",
            group=False,
            active=True,
            enabled=True,
        )
        database.session.add(account)
        database.session.flush()
        actor_id = _actor_id()
        journal = create_journal_draft(_payload(account.code, on_debit=on_debit), user_id=actor_id, assign_identifier=False)
        journal_id = journal.id

        with pytest.raises((JournalValidationError, PostingError), match="no permite afectaci"):
            submit_journal(journal_id, user_id=actor_id)

        persisted = database.session.get(ComprobanteContable, journal_id)
        assert persisted is not None
        assert persisted.status == JOURNAL_STATUS_DRAFT
        assert database.session.execute(select(GLEntry).where(GLEntry.voucher_id == journal_id)).scalars().all() == []


def test_bloqueo_bancario_tiene_traduccion_ingles():
    """El mensaje visible del bloqueo se incorpora al catálogo inglés."""
    po_path = Path(__file__).resolve().parents[1] / "cacao_accounting/translations/en/LC_MESSAGES/messages.po"
    with po_path.open(encoding="utf-8") as catalog_file:
        catalog = read_po(catalog_file)

    assert catalog["La cuenta bancaria %(account_code)s debe afectarse desde el módulo de Bancos."].string == (
        "Bank account %(account_code)s must be posted through the Banking module."
    )
