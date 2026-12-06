# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2085: el listado de cuentas bancarias conserva la compañía."""

from __future__ import annotations

import re
from html import unescape
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

from cacao_accounting.database import Accounts, Bank, BankAccount, database


def _pagination_href_with_page(response_html: str, page: int) -> str:
    """Return a rendered pagination link targeting the requested page."""
    for href, _label in re.findall(r'<a\b[^>]*href="([^"]+)"[^>]*>(.*?)</a>', response_html, re.DOTALL):
        normalized_href = unescape(href)
        if parse_qs(urlparse(normalized_href).query).get("page") == [str(page)]:
            return normalized_href
    raise AssertionError(f"No se encontró el enlace de paginación para la página {page}.")


def test_busqueda_y_paginacion_conservan_company(app, entorno_contable, authenticated_client):
    """Search and pagination retain the explicit company filter and results."""
    suffix = uuid4().hex[:8]
    with app.app_context():
        banco = Bank(name=f"Banco {suffix}", is_active=True)
        cuenta_gl = Accounts(
            code=f"BANK-{suffix}",
            name="Cuenta bancaria",
            entity="cacao",
            group=False,
            active=True,
            enabled=True,
            account_type="bank",
        )
        cuenta_gl_alpha = Accounts(
            code=f"BANKA-{suffix}",
            name="Cuenta bancaria Alpha",
            entity="alpha",
            group=False,
            active=True,
            enabled=True,
            account_type="bank",
            currency="USD",
        )
        database.session.add_all([banco, cuenta_gl, cuenta_gl_alpha])
        database.session.flush()
        for index in range(12):
            database.session.add(
                BankAccount(
                    company="cacao",
                    bank_id=banco.id,
                    account_name=f"Cuenta {suffix} {index:02d}",
                    account_no=f"{suffix}-{index:02d}",
                    gl_account_id=cuenta_gl.id,
                    currency="NIO",
                    is_active=True,
                )
            )
        unrelated_no = f"OTHER-{uuid4().hex[:8]}"
        database.session.add(
            BankAccount(
                company="cacao",
                bank_id=banco.id,
                account_name="Cuenta sin marcador de búsqueda",
                account_no=unrelated_no,
                gl_account_id=cuenta_gl.id,
                currency="NIO",
                is_active=True,
            )
        )
        alpha_account_numbers = {f"{suffix}-A{index:02d}" for index in range(2)}
        for index, account_no in enumerate(sorted(alpha_account_numbers)):
            database.session.add(
                BankAccount(
                    company="alpha",
                    bank_id=banco.id,
                    account_name=f"Cuenta {suffix} Alpha {index:02d}",
                    account_no=account_no,
                    gl_account_id=cuenta_gl_alpha.id,
                    currency="USD",
                    is_active=True,
                )
            )
        database.session.commit()

    client = authenticated_client()
    response = client.get("/cash_management/bank-account/list?company=cacao")

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert 'name="company" value="cacao"' in html
    first_page_href = _pagination_href_with_page(html, 2)
    assert parse_qs(urlparse(first_page_href).query)["company"] == ["cacao"]

    search_url = f"/cash_management/bank-account/list?company=cacao&search={suffix}"
    search_response = client.get(search_url)
    assert search_response.status_code == 200
    search_html = search_response.get_data(as_text=True)
    assert unrelated_no not in search_html
    assert all(account_no not in search_html for account_no in alpha_account_numbers)
    second_page_href = _pagination_href_with_page(search_html, 2)
    page_query = parse_qs(urlparse(second_page_href).query)
    assert page_query["company"] == ["cacao"]
    assert page_query["search"] == [suffix]

    second_page = client.get(second_page_href)
    assert second_page.status_code == 200
    second_page_html = second_page.get_data(as_text=True)
    assert unrelated_no not in second_page_html
    assert all(account_no not in second_page_html for account_no in alpha_account_numbers)
    visible_account_numbers = {
        account_no
        for account_no in (f"{suffix}-{index:02d}" for index in range(12))
        if account_no in search_html or account_no in second_page_html
    }
    assert visible_account_numbers == {f"{suffix}-{index:02d}" for index in range(12)}
