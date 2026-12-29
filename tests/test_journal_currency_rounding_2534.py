# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2534: el residuo de redondeo también se corrige en comprobantes manuales."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import select

from cacao_accounting.contabilidad.journal_service import (
    JOURNAL_ROUNDING_LINE_MARKER,
    JournalValidationError,
    cancel_submitted_journal,
    create_journal_draft,
    list_journal_lines,
    submit_journal,
    update_journal_draft,
    validate_journal_preview,
)
from cacao_accounting.database import (
    Accounts,
    Book,
    CompanyDefaultAccount,
    Currency,
    ExchangeRate,
    GLEntry,
    User,
    database,
)

FECHA = date(2026, 5, 15)


def _admin_id() -> str:
    return str(database.session.execute(select(User.id).filter_by(user="admin")).scalar_one())


def _prepare_environment(decimal_places: int = 2, currency_code: str = "USD") -> tuple[str, str]:
    """Configure a foreign book, its rate, and the rounding account."""
    if database.session.execute(select(Currency).filter_by(code=currency_code)).scalar_one_or_none() is None:
        database.session.add(Currency(code=currency_code, name="Moneda de prueba", decimals=decimal_places, active=True))
    book = database.session.execute(select(Book).filter_by(code="DEFAULT_BOOK")).scalar_one()
    book.currency = currency_code
    for account in database.session.execute(select(Accounts).filter(Accounts.code.in_(["1101", "4101"]))).scalars():
        account.active = account.enabled = True
        account.group = False
    rate = database.session.execute(
        select(ExchangeRate).filter_by(origin="NIO", destination=currency_code, date=FECHA)
    ).scalar_one_or_none()
    if rate is None:
        database.session.add(ExchangeRate(origin="NIO", destination=currency_code, rate=Decimal("0.027304276"), date=FECHA))
    rounding = Accounts(
        entity="cacao",
        code=f"RND{uuid4().hex[:6].upper()}",
        name="Ajuste de redondeo",
        classification="expense",
        account_type="expense",
        active=True,
        enabled=True,
        group=False,
    )
    database.session.add(rounding)
    database.session.flush()
    defaults = database.session.execute(select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
    defaults.default_rounding_account_id = rounding.id
    database.session.commit()
    return _admin_id(), str(rounding.id)


def _payload(amounts: tuple[str, str, str], reference: str | None = None) -> dict[str, object]:
    debit_a, debit_b, credit = amounts
    return {
        "company": "cacao",
        "posting_date": FECHA.isoformat(),
        "books": ["DEFAULT_BOOK"],
        "reference": reference or f"ROUND-JOURNAL-{uuid4().hex[:10]}",
        "transaction_currency": "NIO",
        "base_currency": "NIO",
        "exchange_rate": "1",
        "lines": [
            {"order": 1, "account": "1101", "debit": debit_a, "credit": "", "currency": "NIO"},
            {"order": 2, "account": "1101", "debit": debit_b, "credit": "", "currency": "NIO"},
            {"order": 3, "account": "4101", "debit": "", "credit": credit, "currency": "NIO"},
        ],
    }


def _rounding_lines(journal_id: str) -> list[object]:
    return [line for line in list_journal_lines(journal_id) if line.reference1 == JOURNAL_ROUNDING_LINE_MARKER]


@pytest.mark.parametrize(
    ("decimal_places", "currency_code", "amounts", "expected_value"),
    [
        (2, "USD", ("50.01", "50.01", "100.02"), Decimal("-0.01")),
        (3, "T3R", ("50.01", "50.01", "100.02"), Decimal("0.001")),
    ],
)
def test_diario_agrega_corrector_por_libro_y_posting_balancea(
    entorno_contable_aislado, decimal_places, currency_code, amounts, expected_value
):
    """Un diario válido en NIO no se rechaza por el residual de la moneda del libro."""
    app = entorno_contable_aislado.app
    with app.app_context():
        actor_id, rounding_id = _prepare_environment(decimal_places, currency_code)
        payload = _payload(amounts)
        validate_journal_preview(payload, user_id=actor_id)
        assert not database.session.scalars(select(GLEntry)).all()
        journal = create_journal_draft(payload, user_id=actor_id, assign_identifier=False)
        rounding_lines = _rounding_lines(journal.id)
        assert len(rounding_lines) == 1
        rounding_line = rounding_lines[0]
        assert str(rounding_line.account) == database.session.get(Accounts, rounding_id).code
        assert rounding_line.book == "DEFAULT_BOOK"
        assert rounding_line.currency_id == currency_code
        assert _value(rounding_line) == expected_value

        submit_journal(journal.id, user_id=actor_id)
        entries = list(
            database.session.execute(select(GLEntry).filter_by(voucher_type="journal_entry", voucher_id=journal.id)).scalars()
        )
        assert entries
        debit = sum((entry.debit or Decimal("0") for entry in entries), Decimal("0"))
        credit = sum((entry.credit or Decimal("0") for entry in entries), Decimal("0"))
        assert debit == credit
        rounding_entries = [entry for entry in entries if entry.account_id == rounding_id]
        assert len(rounding_entries) == 1
        if expected_value < 0:
            assert rounding_entries[0].credit == abs(expected_value)
        else:
            assert rounding_entries[0].debit == expected_value

        cancel_submitted_journal(journal.id, user_id=actor_id, reason="Prueba de reversión del redondeo")
        all_entries = list(
            database.session.execute(select(GLEntry).filter_by(voucher_type="journal_entry", voucher_id=journal.id)).scalars()
        )
        for account_id in {entry.account_id for entry in all_entries}:
            account_entries = [entry for entry in all_entries if entry.account_id == account_id]
            assert (
                sum(
                    ((entry.debit or Decimal("0")) - (entry.credit or Decimal("0")) for entry in account_entries), Decimal("0")
                )
                == 0
            )


def test_actualizar_diario_no_duplica_la_linea_de_redondeo(entorno_contable_aislado):
    """Reeditar el diario reemplaza el corrector anterior, no acumula otro."""
    app = entorno_contable_aislado.app
    with app.app_context():
        actor_id, _rounding_id = _prepare_environment(2, "USD")
        reference = f"ROUND-UPDATE-{uuid4().hex[:10]}"
        journal = create_journal_draft(
            _payload(("50.01", "50.01", "100.02"), reference), user_id=actor_id, assign_identifier=False
        )
        assert len(_rounding_lines(journal.id)) == 1

        updated = update_journal_draft(
            journal.id,
            _payload(("25.00", "25.00", "50.00"), reference),
            user_id=actor_id,
        )
        rounding_lines = _rounding_lines(updated.id)
        assert len(rounding_lines) == 1
        assert abs(_value(rounding_lines[0])) == Decimal("0.01")


def test_diario_sin_residual_no_crea_corrector(entorno_contable_aislado):
    """Si el libro usa la misma moneda, no se registra un ajuste ficticio."""
    app = entorno_contable_aislado.app
    with app.app_context():
        book = database.session.execute(select(Book).filter_by(code="DEFAULT_BOOK")).scalar_one()
        book.currency = "NIO"
        for account in database.session.execute(select(Accounts).filter(Accounts.code.in_(["1101", "4101"]))).scalars():
            account.active = account.enabled = True
            account.group = False
        database.session.commit()
        journal = create_journal_draft(
            _payload(("50.01", "50.01", "100.02")),
            user_id=_admin_id(),
            assign_identifier=False,
        )
        assert _rounding_lines(journal.id) == []


def test_diario_sin_cuenta_de_redondeo_falla_de_forma_accionable(entorno_contable_aislado):
    """El residual explicable no se oculta si falta la cuenta configurada."""
    app = entorno_contable_aislado.app
    with app.app_context():
        actor_id, _rounding_id = _prepare_environment(2, "USD")
        defaults = database.session.execute(select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
        defaults.default_rounding_account_id = None
        database.session.commit()
        with pytest.raises(JournalValidationError, match="Configure la cuenta de redondeo"):
            create_journal_draft(_payload(("50.01", "50.01", "100.02")), user_id=actor_id, assign_identifier=False)


def test_desbalance_material_sigue_rechazado(entorno_contable_aislado):
    """Una diferencia no explicable por cuantización no se corrige."""
    app = entorno_contable_aislado.app
    with app.app_context():
        actor_id, _rounding_id = _prepare_environment(2, "USD")
        with pytest.raises(JournalValidationError, match="no esta balanceado por libro"):
            create_journal_draft(_payload(("50.01", "50.01", "99.00")), user_id=actor_id, assign_identifier=False)


def test_posting_reconstruye_el_corrector_de_un_diario_programatico(entorno_contable_aislado):
    """El posting corrige diarios creados fuera del servicio de captura."""
    app = entorno_contable_aislado.app
    with app.app_context():
        actor_id, rounding_id = _prepare_environment(2, "USD")
        journal = create_journal_draft(
            _payload(("50.01", "50.01", "100.02")),
            user_id=actor_id,
            assign_identifier=False,
        )
        rounding_line = _rounding_lines(journal.id)[0]
        database.session.delete(rounding_line)
        database.session.flush()
        assert _rounding_lines(journal.id) == []

        submit_journal(journal.id, user_id=actor_id)
        entries = list(
            database.session.execute(select(GLEntry).filter_by(voucher_type="journal_entry", voucher_id=journal.id)).scalars()
        )
        persisted_rounding = _rounding_lines(journal.id)
        assert persisted_rounding
        debit = sum((entry.debit or Decimal("0") for entry in entries), Decimal("0"))
        credit = sum((entry.credit or Decimal("0") for entry in entries), Decimal("0"))
        assert debit == credit
        rounding_entries = [entry for entry in entries if entry.account_id == rounding_id]
        assert len(rounding_entries) == 1
        # El corrector del GL debe provenir de una línea documental persistida:
        # no se aceptan entradas GL-only sin evidencia en el comprobante.
        assert len(entries) == len(list_journal_lines(journal.id))
        gl_value = (rounding_entries[0].debit or Decimal("0")) - (rounding_entries[0].credit or Decimal("0"))
        assert gl_value == _value(persisted_rounding[0])


def _value(line: object) -> Decimal:
    return Decimal(str(getattr(line, "value", 0) or 0))
