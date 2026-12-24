# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2825 (CC-072): borradores, fechas, filtros y anulación de gastos de caja chica."""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import select

from cacao_accounting.bancos.services import (
    PettyCashExpenseDetails,
    PettyCashExpenseLine,
    PettyCashExpenseTaxLineInput,
    cancel_petty_cash_expense,
    create_petty_cash_expense,
    create_petty_cash_replenishment,
    get_petty_cash_rendition_draft,
    petty_cash_ledger_balance,
    petty_cash_pending_replenishment_total,
    post_petty_cash_expense_draft,
    post_petty_cash_rendition_draft,
    save_petty_cash_expense_draft,
    save_petty_cash_rendition_draft,
)
from cacao_accounting.database import (
    AccountingPeriod,
    Accounts,
    AuditTrail,
    Book,
    ComprobanteContable,
    CostCenter,
    DocumentTransition,
    GLEntry,
    PettyCashAccount,
    PettyCashExpense,
    PettyCashExpenseTaxLine,
    PettyCashVoucher,
    User,
    database,
)

FECHA_MAYO = date(2026, 5, 15)
FECHA_JUNIO = date(2026, 6, 10)
FECHA_JUNIO_2 = date(2026, 6, 11)


def _cliente(app, user_id: str):
    """Autentica un cliente de prueba como el usuario indicado."""
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = user_id
        session["_fresh"] = True
    return client


def _escenario() -> dict[str, str]:
    """Crea fondo con saldo contable, centro de costo y período de junio abierto."""
    suffix = uuid4().hex[:6]
    fund_account = Accounts(
        entity="cacao",
        code=f"PC-D-{suffix}",
        name="Caja borrador #2825",
        account_type="petty_cash",
        classification="asset",
        currency="NIO",
        group=False,
        active=True,
        enabled=True,
    )
    cost_center = CostCenter(
        entity="cacao",
        code=f"CD{suffix.upper()}",
        name="Centro borrador #2825",
        active=True,
        enabled=True,
    )
    database.session.add_all([fund_account, cost_center])
    database.session.flush()
    fund = PettyCashAccount(
        company="cacao",
        account_id=fund_account.id,
        name=f"Fondo borrador {suffix}",
        currency="NIO",
        float_amount=Decimal("1000"),
        is_active=True,
        is_default=True,
    )
    database.session.add(fund)
    database.session.flush()
    book_id = database.session.execute(select(Book.id).filter_by(is_primary=True)).scalar_one()
    database.session.add(
        GLEntry(
            company="cacao",
            ledger_id=book_id,
            account_id=fund_account.id,
            posting_date=FECHA_MAYO,
            debit=Decimal("1000"),
            credit=Decimal("0"),
            debit_in_account_currency=Decimal("1000"),
            credit_in_account_currency=Decimal("0"),
            account_currency="NIO",
            company_currency="NIO",
            voucher_type="journal_entry",
            voucher_id=f"FUND-{suffix}",
        )
    )
    if database.session.get(AccountingPeriod, "P2026-06") is None:
        database.session.add(
            AccountingPeriod(
                id="P2026-06",
                entity="cacao",
                fiscal_year_id="FY2026",
                name="Junio 2026",
                start=date(2026, 6, 1),
                end=date(2026, 6, 30),
                enabled=True,
                is_closed=False,
            )
        )
    database.session.commit()
    admin_id = str(database.session.execute(select(User.id).filter_by(user="admin")).scalar_one())
    return {
        "fund": str(fund.id),
        "fund_account": str(fund_account.id),
        "cost_center": cost_center.code,
        "admin": admin_id,
        "book": str(book_id),
    }


def _crear_vale(ids: dict[str, str], amount: Decimal = Decimal("100")) -> str:
    """Crea un vale entregado para pruebas de rendición."""
    voucher = PettyCashVoucher(
        company="cacao",
        petty_cash_id=ids["fund"],
        posting_date=FECHA_JUNIO,
        delivered_on=FECHA_JUNIO,
        delivered_to="Ana QA",
        concept="Vale borrador #2825",
        amount=amount,
        transaction_currency="NIO",
        voucher_status="entregado",
        docstatus=1,
    )
    database.session.add(voucher)
    database.session.commit()
    return str(voucher.id)


def _postear_gasto(ids: dict[str, str], *, concept: str, amount: Decimal, fecha: date):
    """Postea un gasto real mediante el servicio existente."""
    return create_petty_cash_expense(
        company="cacao",
        petty_cash_id=ids["fund"],
        expense_account_code="5201",
        concept=concept,
        amount=amount,
        cost_center_code=ids["cost_center"],
        details=PettyCashExpenseDetails(posted_date=fecha, actor_id=ids["admin"]),
    )


def test_borrador_directo_no_afecta_caja_ni_gl_y_se_contabiliza_una_vez(entorno_contable_aislado):
    """Guardar y editar un borrador no mueve caja/GL; postearlo lo hace una sola vez."""
    del entorno_contable_aislado
    ids = _escenario()
    journal_count_before = len(database.session.execute(select(ComprobanteContable.id)).scalars().all())

    draft = save_petty_cash_expense_draft(
        company="cacao",
        petty_cash_id=ids["fund"],
        expense_account_code="5201",
        concept="Borrador C$60",
        amount=Decimal("60"),
        cost_center_code=ids["cost_center"],
        details=PettyCashExpenseDetails(posted_date=FECHA_JUNIO, actor_id=ids["admin"]),
    )

    assert draft.docstatus == 0
    assert draft.journal_id is None
    assert draft.document_no is None
    assert draft.posting_date == FECHA_JUNIO
    assert draft.amount == Decimal("60.00000000")
    assert len(database.session.execute(select(ComprobanteContable.id)).scalars().all()) == journal_count_before
    assert database.session.execute(select(GLEntry.id).where(GLEntry.voucher_id == draft.id)).scalars().all() == []
    fund = database.session.get(PettyCashAccount, ids["fund"])
    assert fund is not None
    assert petty_cash_ledger_balance(fund) == Decimal("1000")
    assert petty_cash_pending_replenishment_total(fund) == Decimal("0")

    updated = save_petty_cash_expense_draft(
        company="cacao",
        petty_cash_id=ids["fund"],
        expense_account_code="5201",
        concept="Borrador C$60 editado",
        amount=Decimal("60"),
        cost_center_code=ids["cost_center"],
        details=PettyCashExpenseDetails(posted_date=FECHA_JUNIO_2, actor_id=ids["admin"]),
        expense_id=draft.id,
    )

    assert updated.id == draft.id
    assert updated.concept == "Borrador C$60 editado"
    assert updated.posting_date == FECHA_JUNIO_2
    assert len(database.session.execute(select(PettyCashExpense)).scalars().all()) == 1
    assert database.session.execute(select(GLEntry.id).where(GLEntry.voucher_id == draft.id)).scalars().all() == []

    posted = post_petty_cash_expense_draft(draft.id, actor_id=ids["admin"])

    assert posted.docstatus == 1
    assert posted.journal_id is not None
    assert posted.document_no
    assert posted.posting_date == FECHA_JUNIO_2
    journal = database.session.get(ComprobanteContable, posted.journal_id)
    assert journal is not None and journal.status == "submitted"
    entries = (
        database.session.execute(
            select(GLEntry).where(GLEntry.voucher_id == posted.journal_id, GLEntry.ledger_id == ids["book"])
        )
        .scalars()
        .all()
    )
    assert len(entries) == 2
    assert sum((entry.debit for entry in entries), Decimal("0")) == Decimal("60")
    assert sum((entry.credit for entry in entries), Decimal("0")) == Decimal("60")
    assert petty_cash_ledger_balance(fund) == Decimal("940")

    with pytest.raises(ValueError, match="borrador"):
        post_petty_cash_expense_draft(draft.id, actor_id=ids["admin"])
    assert (
        len(
            database.session.execute(select(ComprobanteContable.id).where(ComprobanteContable.id == posted.journal_id))
            .scalars()
            .all()
        )
        == 1
    )


def test_borrador_directo_por_http_se_guarda_edita_y_contabiliza(entorno_contable_aislado):
    """La UI permite guardar, reabrir, editar y contabilizar un borrador con su fecha."""
    app = entorno_contable_aislado.app
    ids = _escenario()
    client = _cliente(app, ids["admin"])
    form_html = client.get("/cash_management/petty-cash-expense/new").get_data(as_text=True)
    assert "Guardar borrador" in form_html
    assert "Guardar y contabilizar" in form_html

    data = {
        "company": "cacao",
        "petty_cash_id": ids["fund"],
        "expense_account_code": "5201",
        "concept": "Borrador UI C$60",
        "amount": "60",
        "cost_center_code": ids["cost_center"],
        "posting_date": FECHA_JUNIO.isoformat(),
        "action": "draft",
    }
    saved = client.post("/cash_management/petty-cash-expense/new", data=data)
    assert saved.status_code == 302

    expense = database.session.execute(select(PettyCashExpense)).scalar_one()
    assert expense.docstatus == 0 and expense.journal_id is None
    assert expense.posting_date == FECHA_JUNIO
    edit_url = f"/cash_management/petty-cash-expense/{expense.id}/edit"
    edit_html = client.get(edit_url).get_data(as_text=True)
    assert "Borrador UI C$60" in edit_html
    assert f'value="{FECHA_JUNIO.isoformat()}"' in edit_html
    assert 'value="60.00"' in edit_html

    edit_data = {key: value for key, value in data.items() if key != "action"}
    edited = client.post(
        edit_url,
        data={**edit_data, "concept": "Borrador UI C$60 corregido", "amount": "65"},
    )
    assert edited.status_code == 302
    persisted_draft = database.session.get(PettyCashExpense, expense.id)
    assert persisted_draft.concept == "Borrador UI C$60 corregido"
    assert persisted_draft.amount == Decimal("65.00000000")
    assert persisted_draft.docstatus == 0 and persisted_draft.journal_id is None

    listed = client.get(
        "/cash_management/petty-cash-expense/list",
        query_string={
            "company": "cacao",
            "status": "draft",
            "accounting_period_from": "P2026-06",
            "accounting_period_to": "P2026-06",
        },
    ).get_data(as_text=True)
    assert "Borrador UI C$60 corregido" in listed

    posted = client.post(
        edit_url,
        data={
            **edit_data,
            "concept": "Borrador UI C$60 contabilizado",
            "amount": "66",
            "action": "post",
        },
    )
    assert posted.status_code == 302
    persisted = database.session.get(PettyCashExpense, expense.id)
    assert persisted is not None and persisted.docstatus == 1 and persisted.journal_id is not None
    assert persisted.concept == "Borrador UI C$60 contabilizado"
    assert persisted.amount == Decimal("66.00000000")
    assert len(database.session.execute(select(ComprobanteContable)).scalars().all()) == 1

    retry = client.post(f"/cash_management/petty-cash-expense/{expense.id}/post", follow_redirects=True)
    assert retry.status_code == 200
    assert len(database.session.execute(select(ComprobanteContable)).scalars().all()) == 1


def test_contabilizar_borrador_rechaza_periodo_cerrado_sin_efectos(entorno_contable_aislado):
    """Un período cerrado bloquea el posteo del borrador y conserva todo intacto."""
    del entorno_contable_aislado
    ids = _escenario()
    draft = save_petty_cash_expense_draft(
        company="cacao",
        petty_cash_id=ids["fund"],
        expense_account_code="5201",
        concept="Borrador período cerrado",
        amount=Decimal("20"),
        cost_center_code=ids["cost_center"],
        details=PettyCashExpenseDetails(posted_date=FECHA_JUNIO, actor_id=ids["admin"]),
    )
    period = database.session.get(AccountingPeriod, "P2026-06")
    assert period is not None
    period.is_closed = True
    database.session.commit()
    journals_before = len(database.session.execute(select(ComprobanteContable.id)).scalars().all())

    with pytest.raises(ValueError, match="cerrado"):
        post_petty_cash_expense_draft(draft.id, actor_id=ids["admin"])

    persisted = database.session.get(PettyCashExpense, draft.id)
    assert persisted is not None
    assert persisted.docstatus == 0
    assert persisted.journal_id is None
    assert persisted.document_no is None
    assert len(database.session.execute(select(ComprobanteContable.id)).scalars().all()) == journals_before
    assert database.session.execute(select(GLEntry.id).where(GLEntry.voucher_id == draft.id)).scalars().all() == []


def test_rendicion_respeta_fecha_elegida_y_liquida_el_vale_una_vez(entorno_contable_aislado):
    """El borrador de rendición conserva su fecha elegida y la usa al contabilizar."""
    del entorno_contable_aislado
    ids = _escenario()
    voucher_id = _crear_vale(ids, amount=Decimal("60"))
    lines = (PettyCashExpenseLine("5201", Decimal("60"), ids["cost_center"], "Comprobante A"),)

    draft = save_petty_cash_rendition_draft(
        voucher_id=voucher_id,
        lines=lines,
        actor_id=ids["admin"],
        posting_date=FECHA_JUNIO,
    )
    assert draft.posting_date == FECHA_JUNIO
    persisted = database.session.get(PettyCashExpense, draft.expense_id)
    assert persisted is not None and persisted.posting_date == FECHA_JUNIO and persisted.docstatus == 0
    assert get_petty_cash_rendition_draft(voucher_id).posting_date == FECHA_JUNIO
    voucher = database.session.get(PettyCashVoucher, voucher_id)
    assert voucher is not None and voucher.voucher_status == "entregado"
    assert database.session.execute(select(GLEntry.id).where(GLEntry.voucher_id == persisted.id)).scalars().all() == []

    preserved = save_petty_cash_rendition_draft(
        voucher_id=voucher_id,
        lines=(
            PettyCashExpenseLine("5201", Decimal("50"), ids["cost_center"], "Comprobante A"),
            PettyCashExpenseLine("5201", Decimal("10"), ids["cost_center"], "Comprobante B"),
        ),
        actor_id=ids["admin"],
    )
    assert preserved.expense_id == draft.expense_id
    assert preserved.posting_date == FECHA_JUNIO

    posted = post_petty_cash_rendition_draft(draft.expense_id, actor_id=ids["admin"])
    assert posted.docstatus == 1
    assert posted.posting_date == FECHA_JUNIO
    assert posted.journal_id is not None
    voucher = database.session.get(PettyCashVoucher, voucher_id)
    assert voucher is not None and voucher.voucher_status == "liquidado" and voucher.expense_id == posted.id
    journal = database.session.get(ComprobanteContable, posted.journal_id)
    assert journal is not None and journal.date == FECHA_JUNIO
    with pytest.raises(ValueError, match="borrador"):
        post_petty_cash_rendition_draft(draft.expense_id, actor_id=ids["admin"])


def test_ui_de_rendicion_guarda_y_contabiliza_fecha_elegida(entorno_contable_aislado):
    """La plantilla expone la fecha y la ruta la persiste al guardar y postear."""
    app = entorno_contable_aislado.app
    ids = _escenario()
    voucher_id = _crear_vale(ids, amount=Decimal("60"))
    client = _cliente(app, ids["admin"])
    ruta = f"/cash_management/petty-cash-voucher/{voucher_id}/rendition"

    page = client.get(ruta).get_data(as_text=True)
    assert 'name="posting_date"' in page

    saved = client.post(
        ruta,
        data={
            "action": "save",
            "posting_date": FECHA_JUNIO.isoformat(),
            "rendition_account_0": "5201",
            "rendition_amount_0": "60",
            "rendition_cost_center_0": ids["cost_center"],
        },
    )
    assert saved.status_code == 302
    draft = get_petty_cash_rendition_draft(voucher_id)
    assert draft is not None and draft.posting_date == FECHA_JUNIO
    reopened = client.get(ruta).get_data(as_text=True)
    assert f'value="{FECHA_JUNIO.isoformat()}"' in reopened

    posted = client.post(
        ruta,
        data={
            "action": "post",
            "posting_date": FECHA_JUNIO.isoformat(),
            "rendition_account_0": "5201",
            "rendition_amount_0": "60",
            "rendition_cost_center_0": ids["cost_center"],
        },
    )
    assert posted.status_code == 302
    expense = database.session.get(PettyCashExpense, draft.expense_id)
    assert expense is not None and expense.docstatus == 1 and expense.posting_date == FECHA_JUNIO


def test_filtros_combinados_estado_periodo_busqueda_y_paginacion(entorno_contable_aislado):
    """Búsqueda, estado y período se aplican juntos y la paginación los conserva."""
    app = entorno_contable_aislado.app
    ids = _escenario()
    _postear_gasto(ids, concept="Gasto mayo contabilizado", amount=Decimal("30"), fecha=FECHA_MAYO)
    _postear_gasto(ids, concept="Gasto junio contabilizado", amount=Decimal("40"), fecha=FECHA_JUNIO)
    cancelled = _postear_gasto(ids, concept="Gasto junio anulado", amount=Decimal("25"), fecha=FECHA_JUNIO_2)
    cancel_petty_cash_expense(
        cancelled,
        reason="Anulación de prueba",
        actor_id=ids["admin"],
        cancellation_date=FECHA_JUNIO_2,
    )
    save_petty_cash_expense_draft(
        company="cacao",
        petty_cash_id=ids["fund"],
        expense_account_code="5201",
        concept="Borrador junio único",
        amount=Decimal("60"),
        cost_center_code=ids["cost_center"],
        details=PettyCashExpenseDetails(posted_date=FECHA_JUNIO, actor_id=ids["admin"]),
    )
    voucher_id = _crear_vale(ids, amount=Decimal("10"))
    save_petty_cash_rendition_draft(
        voucher_id=voucher_id,
        lines=(PettyCashExpenseLine("5201", Decimal("10"), ids["cost_center"]),),
        actor_id=ids["admin"],
        posting_date=FECHA_JUNIO,
    )
    for index in range(11):
        save_petty_cash_expense_draft(
            company="cacao",
            petty_cash_id=ids["fund"],
            expense_account_code="5201",
            concept=f"Borrador paginado {index}",
            amount=Decimal("1"),
            cost_center_code=ids["cost_center"],
            details=PettyCashExpenseDetails(posted_date=FECHA_JUNIO, actor_id=ids["admin"]),
        )

    client = _cliente(app, ids["admin"])

    def listar(**params):
        response = client.get("/cash_management/petty-cash-expense/list", query_string=params)
        assert response.status_code == 200
        return response.get_data(as_text=True)

    draft_junio = listar(
        company="cacao",
        status="draft",
        accounting_period_from="P2026-06",
        accounting_period_to="P2026-06",
        search="Borrador junio único",
    )
    assert "Borrador junio único" in draft_junio
    assert "Vale borrador #2825" in listar(
        company="cacao",
        status="draft",
        accounting_period_from="P2026-06",
        accounting_period_to="P2026-06",
        search="Vale borrador #2825",
    )
    assert "Gasto mayo contabilizado" not in draft_junio
    assert "Gasto junio contabilizado" not in draft_junio
    assert 'name="status"' in draft_junio and 'name="accounting_period_from"' in draft_junio
    filtered_forms = [
        form
        for form in re.findall(r"<form\b[^>]*>(.*?)</form>", draft_junio, re.DOTALL)
        if 'name="status"' in form and 'name="accounting_period_from"' in form and 'name="search"' in form
    ]
    assert len(filtered_forms) == 1
    assert re.search(r'<option value="draft"[^>]*selected', filtered_forms[0])

    submitted = listar(
        company="cacao",
        status="submitted",
        accounting_period_from="P2026-06",
        accounting_period_to="P2026-06",
    )
    assert "Gasto junio contabilizado" in submitted
    assert "Gasto mayo contabilizado" not in submitted
    assert "Gasto junio anulado" not in submitted

    cancelled_html = listar(
        company="cacao",
        status="cancelled",
        accounting_period_from="P2026-06",
        accounting_period_to="P2026-06",
    )
    assert "Gasto junio anulado" in cancelled_html
    assert "Gasto junio contabilizado" not in cancelled_html

    paginated = listar(
        company="cacao",
        status="draft",
        accounting_period_from="P2026-06",
        accounting_period_to="P2026-06",
        search="Borrador paginado",
    )
    assert "Página 1 de 2" in paginated
    assert re.search(
        r'href="[^"]*page=2[^"]*status=draft[^"]*accounting_period_from=P2026-06',
        paginated,
    ) or re.search(
        r'href="[^"]*page=2[^"]*accounting_period_to=P2026-06[^"]*status=draft',
        paginated,
    )


def test_anulacion_bloqueada_por_periodo_cerrado_sin_efectos(entorno_contable_aislado):
    """La ruta de anulación rechaza un período cerrado sin reversar ni cambiar estado."""
    app = entorno_contable_aislado.app
    ids = _escenario()
    expense = _postear_gasto(ids, concept="Gasto período cerrado", amount=Decimal("40"), fecha=FECHA_JUNIO)
    journal_id = expense.journal_id
    period = database.session.get(AccountingPeriod, "P2026-06")
    assert period is not None
    period.is_closed = True
    database.session.commit()
    client = _cliente(app, ids["admin"])

    response = client.post(
        f"/cash_management/petty-cash-expense/{expense.id}/cancel",
        data={"reason": "Intento en período cerrado"},
        follow_redirects=True,
    )

    assert response.status_code == 200
    assert "cerrado" in response.get_data(as_text=True).lower()
    persisted = database.session.get(PettyCashExpense, expense.id)
    journal = database.session.get(ComprobanteContable, journal_id)
    assert persisted is not None and persisted.docstatus == 1
    assert persisted.cancelled_at is None and persisted.cancelled_by is None
    assert journal is not None and journal.status == "submitted"
    entries = (
        database.session.execute(select(GLEntry).where(GLEntry.voucher_id == journal_id, GLEntry.ledger_id == ids["book"]))
        .scalars()
        .all()
    )
    assert len(entries) == 2
    assert all(not entry.is_cancelled and not entry.is_reversal for entry in entries)


def test_anulacion_bloqueada_por_gasto_reservado_o_reembolsado_sin_efectos(entorno_contable_aislado):
    """Un gasto reservado o reembolsado no se anula ni deja GL parcial."""
    del entorno_contable_aislado
    ids = _escenario()
    expense = _postear_gasto(ids, concept="Gasto reservado", amount=Decimal("40"), fecha=FECHA_JUNIO)
    replenishment = create_petty_cash_replenishment(
        company="cacao",
        petty_cash_id=ids["fund"],
        expense_ids=[expense.id],
        request_date=date(2026, 6, 20),
        actor_id=ids["admin"],
    )
    journal_id = expense.journal_id

    with pytest.raises(ValueError, match="reservado"):
        cancel_petty_cash_expense(
            expense,
            reason="Intento con gasto reservado",
            actor_id=ids["admin"],
            cancellation_date=FECHA_JUNIO,
        )
    replenishment.status = "reembolsado"
    database.session.commit()
    with pytest.raises(ValueError, match="después de reponer"):
        cancel_petty_cash_expense(
            expense,
            reason="Intento con gasto reembolsado",
            actor_id=ids["admin"],
            cancellation_date=FECHA_JUNIO,
        )

    persisted = database.session.get(PettyCashExpense, expense.id)
    journal = database.session.get(ComprobanteContable, journal_id)
    assert persisted is not None and persisted.docstatus == 1
    assert persisted.cancelled_at is None and persisted.cancelled_by is None
    assert journal is not None and journal.status == "submitted"
    entries = (
        database.session.execute(select(GLEntry).where(GLEntry.voucher_id == journal_id, GLEntry.ledger_id == ids["book"]))
        .scalars()
        .all()
    )
    assert len(entries) == 2
    assert all(not entry.is_cancelled and not entry.is_reversal for entry in entries)


def test_anulacion_elegible_revierte_gl_registra_actor_y_momento(entorno_contable_aislado):
    """Un gasto elegible se anula por la ruta, con reversión GL y trazabilidad."""
    app = entorno_contable_aislado.app
    ids = _escenario()
    expense = _postear_gasto(ids, concept="Gasto anulable", amount=Decimal("40"), fecha=FECHA_JUNIO)
    journal_id = expense.journal_id
    client = _cliente(app, ids["admin"])

    response = client.post(
        f"/cash_management/petty-cash-expense/{expense.id}/cancel",
        data={"reason": "Gasto duplicado"},
        follow_redirects=True,
    )

    assert response.status_code == 200
    persisted = database.session.get(PettyCashExpense, expense.id)
    journal = database.session.get(ComprobanteContable, journal_id)
    assert persisted is not None
    assert persisted.docstatus == 2
    assert persisted.cancel_reason == "Gasto duplicado"
    assert persisted.cancelled_by == ids["admin"]
    assert persisted.cancelled_at is not None
    assert journal is not None
    assert journal.status == "cancelled"
    assert journal.cancelled_by == ids["admin"]
    assert journal.cancelled_at is not None
    entries = (
        database.session.execute(select(GLEntry).where(GLEntry.voucher_id == journal_id, GLEntry.ledger_id == ids["book"]))
        .scalars()
        .all()
    )
    originals = [entry for entry in entries if not entry.is_reversal]
    reversals = [entry for entry in entries if entry.is_reversal]
    assert len(originals) == len(reversals) == 2
    assert all(entry.is_cancelled for entry in originals)
    assert all(not entry.is_cancelled for entry in reversals)
    assert sum((entry.debit for entry in reversals), Decimal("0")) == Decimal("40")
    fund = database.session.get(PettyCashAccount, ids["fund"])
    assert fund is not None and petty_cash_ledger_balance(fund) == Decimal("1000")
    transition = database.session.execute(
        select(DocumentTransition).where(DocumentTransition.source_id == journal_id)
    ).scalar_one_or_none()
    assert transition is not None
    assert transition.actor_user_id == ids["admin"]
    assert transition.reason == "Gasto duplicado"
    audit = database.session.execute(
        select(AuditTrail).where(AuditTrail.document_id == expense.id, AuditTrail.action == "cancelled")
    ).scalar_one_or_none()
    assert audit is not None
    assert audit.actor_user_id == ids["admin"]


def test_borrador_con_impuestos_y_sobregiro_valida_al_contabilizar(entorno_contable_aislado):
    """El borrador conserva líneas fiscales y el sobregiro se exige al postear."""
    del entorno_contable_aislado
    ids = _escenario()
    tax_account = Accounts(
        entity="cacao",
        code=f"IVA-{uuid4().hex[:6]}",
        name="IVA acreditable borrador",
        account_type="tax",
        classification="asset",
        currency="NIO",
        group=False,
        active=True,
        enabled=True,
    )
    database.session.add(tax_account)
    database.session.commit()

    draft = save_petty_cash_expense_draft(
        company="cacao",
        petty_cash_id=ids["fund"],
        expense_account_code="5201",
        concept="Borrador con IVA",
        amount=Decimal("115"),
        cost_center_code=ids["cost_center"],
        details=PettyCashExpenseDetails(
            posted_date=FECHA_JUNIO,
            actor_id=ids["admin"],
            tax_lines=(
                PettyCashExpenseTaxLineInput(
                    concept="IVA 15% incluido",
                    base_amount=Decimal("115"),
                    rate=Decimal("15"),
                    account_id=str(tax_account.id),
                    is_included=True,
                ),
            ),
        ),
    )
    tax_rows = (
        database.session.execute(select(PettyCashExpenseTaxLine).where(PettyCashExpenseTaxLine.expense_id == draft.id))
        .scalars()
        .all()
    )
    assert len(tax_rows) == 1
    assert database.session.execute(select(GLEntry.id).where(GLEntry.voucher_id == draft.id)).scalars().all() == []

    posted = post_petty_cash_expense_draft(draft.id, actor_id=ids["admin"])
    entries = (
        database.session.execute(
            select(GLEntry).where(GLEntry.voucher_id == posted.journal_id, GLEntry.ledger_id == ids["book"])
        )
        .scalars()
        .all()
    )
    assert len(entries) == 3
    tax_entry = next(entry for entry in entries if entry.account_id == tax_account.id)
    assert tax_entry.debit == Decimal("15")
    assert (
        len(
            database.session.execute(select(PettyCashExpenseTaxLine).where(PettyCashExpenseTaxLine.expense_id == draft.id))
            .scalars()
            .all()
        )
        == 1
    )

    over = save_petty_cash_expense_draft(
        company="cacao",
        petty_cash_id=ids["fund"],
        expense_account_code="5201",
        concept="Borrador con sobregiro no autorizado",
        amount=Decimal("1500"),
        cost_center_code=ids["cost_center"],
        details=PettyCashExpenseDetails(posted_date=FECHA_JUNIO, actor_id=ids["admin"]),
    )
    journals_before = len(database.session.execute(select(ComprobanteContable.id)).scalars().all())
    with pytest.raises(ValueError, match="sobregiro"):
        post_petty_cash_expense_draft(over.id, actor_id=ids["admin"])
    persisted = database.session.get(PettyCashExpense, over.id)
    assert persisted is not None and persisted.docstatus == 0 and persisted.journal_id is None
    assert len(database.session.execute(select(ComprobanteContable.id)).scalars().all()) == journals_before
