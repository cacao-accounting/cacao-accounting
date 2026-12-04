# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2049, #2048, #2046, #2047: estados vacíos traducidos en los listados.

Cada plantilla de listado debe renderizar su mensaje de estado vacío dentro
del ``{% else %}`` del bucle de filas y no debe anunciar una paginación
imposible ("Página 1 de 0") cuando la búsqueda no devuelve registros.
Los mensajes se copian de cada plantilla para no inventar literales.
"""

from __future__ import annotations

import re
from uuid import uuid4

import pytest

MENSAJE_DOCUMENTOS = "No se encontraron documentos para los filtros seleccionados."

LISTADOS = [
    # (#2046) Maestros de ventas e inventario.
    ("/sales/customer/list", "No se encontraron clientes para los filtros seleccionados."),
    ("/inventory/batch/list", "No se encontraron lotes para los filtros seleccionados."),
    ("/inventory/warehouse/list", "No hay bodegas para los filtros o el alcance de compañía actual."),
    # (#2047/#2049/#2048) Listados transaccionales de ventas.
    ("/sales/quotation/list", MENSAJE_DOCUMENTOS),
    ("/sales/sales-invoice/list", MENSAJE_DOCUMENTOS),
    ("/sales/sales-order/list", MENSAJE_DOCUMENTOS),
    ("/sales/sales-request/list", MENSAJE_DOCUMENTOS),
    ("/sales/delivery-note/list", MENSAJE_DOCUMENTOS),
    ("/sales/sales-invoice/debit-note/list", MENSAJE_DOCUMENTOS),
    ("/sales/sales-invoice/return/list", MENSAJE_DOCUMENTOS),
]


def _busqueda_vacia() -> str:
    """Término de búsqueda que no coincide con ningún registro sembrado."""
    return f"SIN-RESULTADOS-{uuid4().hex[:12]}"


def _tiene_enlace_a_pagina(html: str, ruta: str) -> bool:
    """Confirma que el enlace de página dos usa el listado solicitado."""
    enlaces = re.findall(r'<a\b[^>]*href="([^"]+)"', html)
    return any(ruta in enlace and "page=2" in enlace for enlace in enlaces)


def _sembrar_notas_pago(app) -> tuple[list[str], str, set[str], set[str]]:
    """Crea once notas de débito y crédito para probar dos páginas."""
    from datetime import date

    from cacao_accounting.database import PaymentEntry, database

    ids: list[str] = []
    debitos: set[str] = set()
    creditos: set[str] = set()
    sufijo = uuid4().hex[:8]
    with app.app_context():
        for index in range(11):
            debit = PaymentEntry(
                company="cacao",
                payment_type="debit_note",
                document_no=f"ND-PAG-{sufijo}-{index:02d}",
                party_name="Cliente",
                posting_date=date(2026, 5, 15),
                paid_amount=1,
            )
            credit = PaymentEntry(
                company="cacao",
                payment_type="credit_note",
                document_no=f"NC-PAG-{sufijo}-{index:02d}",
                party_name="Cliente",
                posting_date=date(2026, 5, 15),
                paid_amount=1,
            )
            database.session.add_all([debit, credit])
            database.session.flush()
            ids.extend([debit.id, credit.id])
            debitos.add(debit.document_no)
            creditos.add(credit.document_no)
        database.session.commit()
    return ids, sufijo, debitos, creditos


def _paginas_de_listado(client, ruta: str, busqueda: str) -> list[str]:
    """Obtiene la primera y segunda páginas de una búsqueda aislada."""
    respuestas = [
        client.get(f"{ruta}?search={busqueda}"),
        client.get(f"{ruta}?search={busqueda}&page=2"),
    ]
    assert all(response.status_code == 200 for response in respuestas)
    return [response.get_data(as_text=True).replace("&amp;", "&") for response in respuestas]


def _afirmar_distribucion_de_paginas(paginas: list[str], incluidas: set[str], excluidas: set[str]) -> None:
    """Verifica diez documentos en página uno, uno en página dos y sin mezcla."""
    coincidencias = [{numero for numero in incluidas if numero in pagina} for pagina in paginas]
    assert len(coincidencias[0]) == 10
    assert len(coincidencias[1]) == 1
    assert coincidencias[0].isdisjoint(coincidencias[1])
    assert coincidencias[0] | coincidencias[1] == incluidas
    assert all(not any(numero in pagina for numero in excluidas) for pagina in paginas)


def _sembrar_devoluciones(app) -> tuple[list[str], str]:
    """Crea once documentos de devolución para probar la paginación O2C."""
    from datetime import date
    from decimal import Decimal

    from cacao_accounting.database import SalesInvoice, database

    ids: list[str] = []
    sufijo = uuid4().hex[:8]
    with app.app_context():
        for indice in range(11):
            factura = SalesInvoice(
                company="cacao",
                posting_date=date(2026, 5, 15),
                docstatus=1,
                document_type="sales_return",
                document_no=f"DEV-PAG-{sufijo}-{indice:02d}",
                customer_name="Cliente devolución",
                transaction_currency="NIO",
                base_currency="NIO",
                exchange_rate=Decimal("1"),
                grand_total=Decimal("1"),
                total=Decimal("1"),
                outstanding_amount=Decimal("0"),
            )
            database.session.add(factura)
            database.session.flush()
            ids.append(factura.id)
        database.session.commit()
    return ids, sufijo


def _eliminar_registros(app, modelo, ids: list[str]) -> None:
    """Elimina las filas temporales creadas por un escenario de listado."""
    from cacao_accounting.database import database

    with app.app_context():
        database.session.execute(database.delete(modelo).where(modelo.id.in_(ids)))
        database.session.commit()


@pytest.mark.parametrize(("ruta", "mensaje"), LISTADOS)
def test_listado_vacio_muestra_estado_traducido_y_sin_paginacion_imposible(authenticated_client, ruta, mensaje):
    """La búsqueda sin coincidencias muestra el estado vacío de la plantilla."""
    respuesta = authenticated_client().get(f"{ruta}?search={_busqueda_vacia()}")

    assert respuesta.status_code == 200
    html = respuesta.get_data(as_text=True)
    assert mensaje in html, f"El listado {ruta} debe mostrar su estado vacío traducido."
    assert "Página 1 de 0" not in html, "No debe anunciarse una paginación sin resultados."


def test_nota_debito_y_devolucion_conservan_su_tipo_documental(authenticated_client):
    """Los dos callers del template compartido enlazan al tipo correcto (#2047)."""
    client = authenticated_client()
    busqueda = _busqueda_vacia()

    debito = client.get(f"/sales/sales-invoice/debit-note/list?search={busqueda}").get_data(as_text=True)
    devolucion = client.get(f"/sales/sales-invoice/return/list?search={busqueda}").get_data(as_text=True)

    assert "document_type=sales_debit_note" in debito
    assert "document_type=sales_return" in devolucion


def test_paginacion_de_notas_conserva_su_endpoint(app, authenticated_client):
    """#2047: la página siguiente de notas no apunta al listado de devoluciones."""
    from cacao_accounting.database import PaymentEntry

    ids, sufijo, debit_numbers, credit_numbers = _sembrar_notas_pago(app)

    try:
        client = authenticated_client("admin")
        debit_bodies = _paginas_de_listado(client, "/cash_management/payment/debit-note/list", f"ND-PAG-{sufijo}")
        credit_bodies = _paginas_de_listado(client, "/cash_management/payment/credit-note/list", f"NC-PAG-{sufijo}")
        assert _tiene_enlace_a_pagina(debit_bodies[0], "/cash_management/payment/debit-note/list")
        assert _tiene_enlace_a_pagina(credit_bodies[0], "/cash_management/payment/credit-note/list")
        _afirmar_distribucion_de_paginas(debit_bodies, debit_numbers, credit_numbers)
        _afirmar_distribucion_de_paginas(credit_bodies, credit_numbers, debit_numbers)
    finally:
        _eliminar_registros(app, PaymentEntry, ids)


def test_paginacion_de_devoluciones_de_venta_conserva_su_endpoint(app, authenticated_client):
    """#2047: la segunda página de devoluciones O2C usa su propio listado."""
    from cacao_accounting.database import SalesInvoice

    ids, sufijo = _sembrar_devoluciones(app)

    try:
        client = authenticated_client("admin")
        pagina_html = _paginas_de_listado(client, "/sales/sales-invoice/return/list", f"DEV-PAG-{sufijo}")
        assert _tiene_enlace_a_pagina(pagina_html[0], "/sales/sales-invoice/return/list")
        assert "/sales/sales-invoice/debit-note/list" not in pagina_html[0]
        paginas = [{indice for indice in range(11) if f"DEV-PAG-{sufijo}-{indice:02d}" in cuerpo} for cuerpo in pagina_html]
        assert len(paginas[0]) == 10
        assert len(paginas[1]) == 1
        assert paginas[0].isdisjoint(paginas[1])
    finally:
        _eliminar_registros(app, SalesInvoice, ids)
