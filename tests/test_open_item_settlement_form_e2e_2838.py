# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Formulario dinámico de conciliación: contexto vigente y respuestas atrasadas (#2838)."""

import asyncio
import threading
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from cacao_accounting.database import (
    ARAPLedgerBookEntry,
    ARAPLedgerEntry,
    ARAPOpenItem,
    Accounts,
    Book,
    GLEntry,
    Party,
    PaymentEntry,
    SalesInvoice,
    User,
    database,
)

CARGAR = "Cargar partidas"
CONCILIAR = "Conciliar partidas seleccionadas"
FECHA_E2E = date(2026, 5, 1)


def _seed_nio_item(document_id: str, ledger_type: str, amount: str) -> None:
    """Registra una partida NIO con GL, valoración por libro y proyección."""
    party_code = "CLI001" if ledger_type == "AR" else "PRV001"
    party_type = "customer" if ledger_type == "AR" else "supplier"
    party_id = str(database.session.execute(select(Party.id).filter_by(code=party_code)).scalar_one())
    account_code = "1105" if ledger_type == "AR" else "2101"
    account_id = str(database.session.execute(select(Accounts.id).filter_by(entity="cacao", code=account_code)).scalar_one())
    document_type = "sales_invoice" if ledger_type == "AR" else "payment_entry"
    if document_type == "payment_entry":
        source = PaymentEntry(
            id=document_id,
            company="cacao",
            party_type=party_type,
            party_id=party_id,
            docstatus=1,
            posting_date=FECHA_E2E,
            payment_type="receive",
            currency="NIO",
        )
    else:
        source = SalesInvoice(
            id=document_id,
            company="cacao",
            document_type=document_type,
            docstatus=1,
            posting_date=FECHA_E2E,
            transaction_currency="NIO",
            customer_id=party_id,
        )
    database.session.add(source)
    monto = Decimal(amount)
    ledger = ARAPLedgerEntry(
        company="cacao",
        ledger_type=ledger_type,
        party_type=party_type,
        party_id=party_id,
        document_type=document_type,
        document_id=document_id,
        document_no=document_id,
        economic_line_id=document_id,
        posting_date=FECHA_E2E,
        event_type="opening",
        currency="NIO",
        document_amount=monto,
        voucher_type=document_type,
        voucher_id=document_id,
    )
    database.session.add(ledger)
    database.session.flush()
    signo = monto if ledger_type == "AR" else -monto
    for libro in database.session.execute(select(Book).filter_by(entity="cacao", status="activo")).scalars():
        database.session.add(
            GLEntry(
                company="cacao",
                ledger_id=libro.id,
                account_id=account_id,
                party_type=party_type,
                party_id=party_id,
                posting_date=FECHA_E2E,
                voucher_type=document_type,
                voucher_id=document_id,
                debit=max(signo, Decimal("0")),
                credit=max(-signo, Decimal("0")),
            )
        )
        database.session.add(
            ARAPLedgerBookEntry(
                ledger_entry_id=ledger.id,
                ledger_id=libro.id,
                posting_date=FECHA_E2E,
                document_currency="NIO",
                book_currency=libro.currency,
                document_amount=monto,
                book_amount=monto,
                exchange_rate=Decimal("1"),
                debit=max(signo, Decimal("0")),
                credit=max(-signo, Decimal("0")),
                account_id=account_id,
            )
        )
    database.session.add(
        ARAPOpenItem(
            company="cacao",
            ledger_type=ledger_type,
            party_type=party_type,
            party_id=party_id,
            account_id=account_id,
            document_type=document_type,
            document_id=document_id,
            economic_line_id=document_id,
            posting_date=FECHA_E2E,
            currency="NIO",
            original_amount=abs(monto),
            unallocated_amount=abs(monto),
            direction="debit" if monto > 0 else "credit",
            status="open",
        )
    )
    database.session.flush()


def test_formulario_declara_descarte_de_respuestas_atrasadas(entorno_contable_aislado):
    """La plantilla bloquea el contexto durante la carga y versiona cada solicitud."""
    from flask_login import login_user

    from cacao_accounting.contabilidad.routes import open_item_settlement

    with entorno_contable_aislado.app.test_request_context("/accounting/open-item-settlement?source_module=sales"):
        actor = database.session.execute(select(User).where(User.user == "admin")).scalar_one()
        login_user(actor, force=True)
        html = open_item_settlement()
    assert "loadSeq" in html
    assert "seq !== this.loadSeq" in html
    for control in ("party_id", "application_currency", "posting_date", "period_id"):
        fragment = html.split(f'id="{control}"', 1)[1].split(">", 1)[0]
        assert ':disabled="busy"' in fragment, control


def _servidor(entorno) -> tuple[str, threading.Thread, object]:
    from werkzeug.serving import make_server

    server = make_server("127.0.0.1", 0, entorno.app.wsgi_app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return f"http://127.0.0.1:{server.server_port}", thread, server


def test_contexto_mutado_no_recupera_respuesta_obsoleta(entorno_contable_sqlite_persistente):
    """Un contexto mutado nunca muestra importes de la carga anterior (OPA-65).

    Con la respuesta de candidatos demorada, los selectores quedan bloqueados
    durante la carga; al terminar, cambiar la moneda invalida la lista y el
    guardado, sin recuperar filas del contexto anterior.
    """
    pytest.importorskip("playwright.async_api")
    from playwright.async_api import async_playwright

    entorno = entorno_contable_sqlite_persistente
    with entorno.app.app_context():
        _seed_nio_item("E2E-INV-2838", "AR", "100")
        _seed_nio_item("E2E-PAY-2838", "AR", "-100")
        database.session.commit()

    async def escenario(base_url: str) -> None:
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.goto(f"{base_url}/login")
            await page.fill("#usuario", "admin")
            await page.fill("#acceso", "AdminPass!123")
            await page.click('button[type="submit"]')
            await page.goto(f"{base_url}/accounting/open-item-settlement?source_module=sales")
            await page.wait_for_selector("#party_id")
            await page.select_option("#party_id", label="CLI001 · Cliente Principal SA")

            async def respuesta_atrasada(route):
                response = await route.fetch()
                await asyncio.sleep(1.5)
                await route.fulfill(response=response)

            await page.route("**/open-item-settlement/candidates", respuesta_atrasada)
            await page.get_by_role("button", name=CARGAR).click()
            # Durante la carga en vuelo el contexto queda bloqueado.
            await page.wait_for_function("document.getElementById('application_currency').disabled", timeout=5000)
            await page.wait_for_function("!document.getElementById('application_currency').disabled", timeout=20000)
            await page.wait_for_selector("text=E2E-INV-2838", timeout=5000)
            # Tras la carga, cambiar el contexto invalida la lista y el guardado.
            await page.select_option("#application_currency", "USD")
            await page.wait_for_function(
                "document.querySelectorAll('table tbody tr td div').length === 0"
                " || !document.body.innerText.includes('E2E-INV-2838')",
                timeout=5000,
            )
            submit = page.get_by_role("button", name=CONCILIAR)
            assert await submit.is_disabled()
            await browser.close()

    base_url, thread, server = _servidor(entorno)
    try:
        asyncio.run(escenario(base_url))
    finally:
        server.shutdown()
        thread.join(timeout=5)
