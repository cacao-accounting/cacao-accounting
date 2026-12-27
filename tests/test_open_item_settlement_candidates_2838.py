# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Reconstrucción y valoración de candidatos de conciliación AR/AP."""

from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select, update

from cacao_accounting.contabilidad.arap_allocation import (
    AllocationError,
    SettlementSelection,
    list_settlement_candidates,
    lock_open_item_settlement_plan,
    plan_open_item_settlement,
)
from cacao_accounting.contabilidad.arap_ledger_service import _add_book_entry
from cacao_accounting.contabilidad.arap_settlement_service import (
    SETTLEMENT_ITEM_REFERENCE,
    SETTLEMENT_PAIR_REFERENCE,
    OpenItemSettlementError,
    _reconciliation_status,
    cancel_open_item_settlement,
    post_open_item_settlement,
    prepare_open_item_settlement,
)
from cacao_accounting.database import (
    ARAPLedgerBookEntry,
    ARAPLedgerEntry,
    ARAPOpenItem,
    Accounts,
    AccountingPeriod,
    Book,
    ComprobanteContable,
    Currency,
    DocumentRelation,
    ExchangeRate,
    GLEntry,
    PaymentEntry,
    Party,
    PurchaseInvoice,
    ReconciliationItem,
    SalesInvoice,
    User,
    database,
)

OPENED = date(2026, 5, 15)
APPLIED = date(2026, 5, 20)


def _seed_item(
    party_code,
    ledger_type,
    document_id,
    amount,
    currency="NIO",
    with_projection=True,
    document_type=None,
    all_books=True,
    with_gl=True,
    source_status=1,
):
    """Registra una apertura y su proyección sin depender del formulario de origen."""
    party_type = "customer" if ledger_type == "AR" else "supplier"
    document_type = document_type or ("sales_invoice" if ledger_type == "AR" else "purchase_invoice")
    party_id = str(database.session.execute(select(Party.id).filter_by(code=party_code)).scalar_one())
    account_code = "1105" if ledger_type == "AR" else "2101"
    account_id = str(database.session.execute(select(Accounts.id).filter_by(entity="cacao", code=account_code)).scalar_one())
    if document_type == "payment_entry":
        source = PaymentEntry(
            id=document_id,
            company="cacao",
            party_type=party_type,
            party_id=party_id,
            docstatus=source_status,
            posting_date=OPENED,
            payment_type="receive" if ledger_type == "AR" else "pay",
            currency=currency,
        )
        database.session.add(source)
    elif document_type != "journal_entry":
        source_model = SalesInvoice if ledger_type == "AR" else PurchaseInvoice
        party_field = "customer_id" if ledger_type == "AR" else "supplier_id"
        source = source_model(
            id=document_id,
            company="cacao",
            document_type=document_type,
            docstatus=source_status,
            posting_date=OPENED,
            transaction_currency=currency,
            **{party_field: party_id},
        )
        database.session.add(source)
    ledger = ARAPLedgerEntry(
        company="cacao",
        ledger_type=ledger_type,
        party_type=party_type,
        party_id=party_id,
        document_type=document_type,
        document_id=document_id,
        document_no=document_id,
        economic_line_id=document_id,
        posting_date=OPENED,
        event_type="opening",
        currency=currency,
        document_amount=Decimal(amount),
        voucher_type=document_type,
        voucher_id=document_id,
    )
    database.session.add(ledger)
    database.session.flush()
    books = list(database.session.execute(select(Book).filter_by(entity="cacao", status="activo")).scalars())
    if not all_books:
        books = books[:1]
    signed = Decimal(amount)
    accounting_sign = signed if ledger_type == "AR" else -signed
    for book in books:
        gl_entry = None
        if with_gl:
            gl_entry = GLEntry(
                company="cacao",
                ledger_id=book.id,
                account_id=account_id,
                party_type=party_type,
                party_id=party_id,
                posting_date=OPENED,
                voucher_type=document_type,
                voucher_id=document_id,
                debit=max(accounting_sign, Decimal("0")),
                credit=max(-accounting_sign, Decimal("0")),
            )
            database.session.add(gl_entry)
        _add_book_entry(
            ledger,
            book=book,
            amount=signed,
            gl_entry=gl_entry,
            account_id=account_id if gl_entry is None else None,
        )
    item = None
    if with_projection:
        item = ARAPOpenItem(
            company="cacao",
            ledger_type=ledger_type,
            party_type=party_type,
            party_id=party_id,
            account_id=account_id,
            document_type=document_type,
            document_id=document_id,
            economic_line_id=document_id,
            posting_date=OPENED,
            currency=currency,
            original_amount=abs(Decimal(amount)),
            unallocated_amount=abs(Decimal(amount)),
            direction="debit" if Decimal(amount) > 0 else "credit",
            status="open",
        )
        database.session.add(item)
    database.session.flush()
    return party_id, item


def test_candidatos_reflejan_naturaleza_ap_y_saldo_historico(entorno_contable_aislado):
    """Factura AP acreedora y pago deudor conservan sus saldos en cada corte."""
    with entorno_contable_aislado.app.app_context():
        party_id, invoice = _seed_item("PRV001", "AP", "INV-2838", "100")
        _, payment = _seed_item("PRV001", "AP", "PAY-2838", "-80", document_type="payment_entry")
        database.session.add(
            ARAPLedgerEntry(
                company="cacao",
                ledger_type="AP",
                party_type="supplier",
                party_id=party_id,
                document_type="purchase_invoice",
                document_id="INV-2838",
                economic_line_id="INV-2838",
                posting_date=APPLIED,
                event_type="allocation",
                currency="NIO",
                document_amount=Decimal("-30"),
            )
        )
        invoice.unallocated_amount = Decimal("70")
        database.session.flush()

        before = list_settlement_candidates(
            company="cacao", party_type="supplier", party_id=party_id, application_currency="NIO", at_date=OPENED
        )
        after = list_settlement_candidates(
            company="cacao", party_type="supplier", party_id=party_id, application_currency="NIO", at_date=APPLIED
        )
        by_id = {row.item.document_id: row for row in after}
        assert {row.item.document_id: row.item.outstanding for row in before} == {
            "INV-2838": Decimal("100"),
            "PAY-2838": Decimal("80"),
        }
        assert by_id["INV-2838"].direction == "credit"
        assert by_id["PAY-2838"].direction == "debit"
        assert by_id["INV-2838"].item.outstanding == Decimal("70")
        assert by_id["INV-2838"].original_amount == Decimal("100")
        assert by_id["INV-2838"].item.open_item_id == str(invoice.id)
        assert by_id["PAY-2838"].item.open_item_id == str(payment.id)
        assert all(row.problem is None for row in after)


def test_candidatos_multimoneda_y_tasa_ausente(entorno_contable_aislado):
    """Convierte sin filtrar monedas y expone una partida sin tasa aplicable."""
    with entorno_contable_aislado.app.app_context():
        database.session.add_all(
            [
                Currency(code="EUR", name="Euro", decimals=2, active=True),
                Currency(code="GBP", name="Libra", decimals=2, active=True),
                ExchangeRate(origin="EUR", destination="NIO", rate=Decimal("40"), date=OPENED),
            ]
        )
        database.session.flush()
        party_id, _ = _seed_item("CLI001", "AR", "USD-2838", "100", "USD")
        _seed_item("CLI001", "AR", "EUR-2838", "-20", "EUR")
        _seed_item("CLI001", "AR", "GBP-2838", "10", "GBP")
        candidates = list_settlement_candidates(
            company="cacao", party_type="customer", party_id=party_id, application_currency="NIO", at_date=OPENED
        )
        rows = {row.item.document_id: row for row in candidates}
        assert rows["USD-2838"].outstanding_in_application_currency == Decimal("3650.00")
        assert rows["EUR-2838"].outstanding_in_application_currency == Decimal("800.00")
        assert rows["EUR-2838"].direction == "credit"
        assert rows["GBP-2838"].problem == "missing_rate"
        assert rows["GBP-2838"].outstanding_in_application_currency is None
        usd_rows = list_settlement_candidates(
            company="cacao", party_type="customer", party_id=party_id, application_currency="USD", at_date=OPENED
        )
        eur = next(row for row in usd_rows if row.item.document_id == "EUR-2838")
        assert eur.outstanding_in_application_currency == Decimal("21.92")


def test_sin_identidad_verificable_no_es_seleccionable(entorno_contable_aislado):
    """Un saldo sin proyección no desaparece ni recibe cuenta inventada."""
    with entorno_contable_aislado.app.app_context():
        party_id, _ = _seed_item("CLI001", "AR", "SIN-CUENTA-2838", "25", with_projection=False)
        rows = list_settlement_candidates(
            company="cacao", party_type="customer", party_id=party_id, application_currency="NIO", at_date=OPENED
        )
        candidate = next(row for row in rows if row.item.document_id == "SIN-CUENTA-2838")
        assert candidate.problem == "missing_open_item"
        assert candidate.item.account_id is None
        assert candidate.item.open_item_id is None


def test_comprobante_manual_no_es_candidato_ni_se_admite_en_plan(entorno_contable_aislado):
    """El backend excluye el comprobante aunque se intente incluir manualmente."""
    with entorno_contable_aislado.app.app_context():
        party_id, invoice = _seed_item("CLI001", "AR", "INV-2838", "25")
        _seed_item("CLI001", "AR", "MANUAL-2838", "-25", document_type="journal_entry")
        database.session.add(
            ComprobanteContable(
                id="MANUAL-2838",
                entity="cacao",
                date=OPENED,
                status="submitted",
                voucher_type="journal_entry",
            )
        )
        database.session.flush()
        rows = list_settlement_candidates(
            company="cacao", party_type="customer", party_id=party_id, application_currency="NIO", at_date=OPENED
        )
        assert {row.item.document_id for row in rows} == {"INV-2838"}
        forged = replace(rows[0], item=replace(rows[0].item, document_type="journal_entry"))
        with pytest.raises(AllocationError):
            plan_open_item_settlement(
                [forged], [SettlementSelection(str(invoice.id), Decimal("25"))], application_currency="NIO"
            )


def test_asiento_automatico_con_origen_operativo_no_es_candidato(entorno_contable_aislado):
    """Un asiento contable no es partida conciliable, aunque provenga de un origen operativo."""
    with entorno_contable_aislado.app.app_context():
        party_id, _ = _seed_item("CLI001", "AR", "PAGO-ORIGEN-2838", "10", document_type="payment_entry")
        _seed_item("CLI001", "AR", "ASIENTO-AUTO-2838", "-10", document_type="journal_entry")
        database.session.add(
            ComprobanteContable(
                id="ASIENTO-AUTO-2838",
                entity="cacao",
                date=OPENED,
                status="submitted",
                voucher_type="journal_entry",
            )
        )
        database.session.add(
            DocumentRelation(
                source_type="payment_entry",
                source_id="PAGO-ORIGEN-2838",
                target_type="journal_entry",
                target_id="ASIENTO-AUTO-2838",
                company="cacao",
                qty=Decimal("1"),
                qty_in_base_uom=Decimal("1"),
                relation_type="accounting",
                status="active",
            )
        )
        database.session.flush()
        rows = list_settlement_candidates(
            company="cacao", party_type="customer", party_id=party_id, application_currency="NIO", at_date=OPENED
        )
        assert {row.item.document_id for row in rows} == {"PAGO-ORIGEN-2838"}
        assert all(row.item.document_type != "journal_entry" for row in rows)


def test_documento_no_contabilizado_no_es_candidato(entorno_contable_aislado):
    """Un borrador no es elegible incluso si hay evidencia inconsistente."""
    with entorno_contable_aislado.app.app_context():
        party_id, _ = _seed_item("CLI001", "AR", "BORRADOR-2838", "25", source_status=0)
        rows = list_settlement_candidates(
            company="cacao", party_type="customer", party_id=party_id, application_currency="NIO", at_date=OPENED
        )
        assert all(row.item.document_id != "BORRADOR-2838" for row in rows)


def test_proyeccion_incoherente_no_autoriza_la_partida(entorno_contable_aislado):
    """Una proyección que contradice la apertura no aporta una cuenta confiable."""
    with entorno_contable_aislado.app.app_context():
        party_id, projection = _seed_item("CLI001", "AR", "INCORRECTA-2838", "25")
        projection.original_amount = Decimal("30")
        database.session.flush()
        rows = list_settlement_candidates(
            company="cacao", party_type="customer", party_id=party_id, application_currency="NIO", at_date=OPENED
        )
        candidate = next(row for row in rows if row.item.document_id == "INCORRECTA-2838")
        assert candidate.problem == "inconsistent_open_item"
        assert candidate.item.open_item_id is None
        assert candidate.original_amount is None


def test_partida_sin_todos_los_libros_no_es_elegible(entorno_contable_aislado):
    """Una apertura parcial por libro no se puede aplicar como saldo universal."""
    with entorno_contable_aislado.app.app_context():
        party_id, item = _seed_item("CLI001", "AR", "UN-LIBRO-2838", "25", all_books=False)
        rows = list_settlement_candidates(
            company="cacao", party_type="customer", party_id=party_id, application_currency="NIO", at_date=OPENED
        )
        candidate = next(row for row in rows if row.item.document_id == "UN-LIBRO-2838")
        assert candidate.problem == "incomplete_books"
        with pytest.raises(AllocationError):
            plan_open_item_settlement(rows, [SettlementSelection(str(item.id), Decimal("25"))], application_currency="NIO")


def test_valoracion_sintetica_sin_gl_no_demuestra_cobertura(entorno_contable_aislado):
    """Snapshots de subledger no prueban por sí solos un posting GL real."""
    with entorno_contable_aislado.app.app_context():
        party_id, _ = _seed_item("CLI001", "AR", "SIN-GL-2838", "25", with_gl=False)
        rows = list_settlement_candidates(
            company="cacao", party_type="customer", party_id=party_id, application_currency="NIO", at_date=OPENED
        )
        candidate = next(row for row in rows if row.item.document_id == "SIN-GL-2838")
        assert candidate.problem == "incomplete_books"


def test_contexto_incompleto_se_rechaza(entorno_contable_aislado):
    """La consulta no devuelve saldos de terceros sin un contexto explícito."""
    with entorno_contable_aislado.app.app_context(), pytest.raises(AllocationError):
        list_settlement_candidates(
            company="cacao", party_type="customer", party_id="", application_currency="NIO", at_date=OPENED
        )


def test_plan_n_n_distribuye_importes_sin_modificar_saldos(entorno_contable_aislado):
    """Dos débitos y tres créditos se emparejan respetando cada selección."""
    with entorno_contable_aislado.app.app_context():
        records = {}
        for name, amount in (("D1", "600"), ("D2", "500"), ("C1", "-400"), ("C2", "-350"), ("C3", "-300")):
            document_type = "sales_credit_note" if name.startswith("C") else "sales_invoice"
            party_id, records[name] = _seed_item("CLI001", "AR", f"{name}-2838", amount, document_type=document_type)
        candidates = list_settlement_candidates(
            company="cacao", party_type="customer", party_id=party_id, application_currency="NIO", at_date=OPENED
        )
        selections = [
            SettlementSelection(str(records[name].id), Decimal(amount))
            for name, amount in (("D1", "500"), ("D2", "300"), ("C1", "400"), ("C2", "250"), ("C3", "150"))
        ]
        plan = plan_open_item_settlement(candidates, selections, application_currency="NIO")
        replay = plan_open_item_settlement(reversed(candidates), reversed(selections), application_currency="NIO")
        assert plan.total == Decimal("800")
        assert plan.pairs == replay.pairs
        for selected in selections:
            pair_total = sum(
                (pair.amount for pair in plan.pairs if selected.open_item_id in (pair.debit_id, pair.credit_id)), Decimal("0")
            )
            assert pair_total == selected.amount
        assert {name: row.unallocated_amount for name, row in records.items()} == {
            "D1": Decimal("600"),
            "D2": Decimal("500"),
            "C1": Decimal("400"),
            "C2": Decimal("350"),
            "C3": Decimal("300"),
        }
        actor_id = str(database.session.execute(select(User.id).where(User.user == "admin")).scalar_one())
        settlement, created = prepare_open_item_settlement(
            company="cacao",
            party_type="customer",
            party_id=party_id,
            application_currency="NIO",
            at_date=OPENED,
            period_id="P2026-05",
            selections=selections,
            application_key="opa-16",
            source_module="sales",
            actor_id=actor_id,
        )
        assert created
        post_open_item_settlement(str(settlement.id), actor_id=actor_id)
        assert {name: row.unallocated_amount for name, row in records.items()} == {
            "D1": Decimal("100"),
            "D2": Decimal("200"),
            "C1": Decimal("0"),
            "C2": Decimal("100"),
            "C3": Decimal("150"),
        }
        marker = database.session.execute(
            select(ReconciliationItem).where(
                ReconciliationItem.reconciliation_id == settlement.id,
                ReconciliationItem.reference_type == "arap_settlement_request",
            )
        ).scalar_one()
        assert marker.target_id is None
        pairs = (
            database.session.execute(
                select(ReconciliationItem).where(
                    ReconciliationItem.reconciliation_id == settlement.id,
                    ReconciliationItem.reference_type == SETTLEMENT_PAIR_REFERENCE,
                )
            )
            .scalars()
            .all()
        )
        assert sum((row.amount for row in pairs), Decimal("0")) == Decimal("800")


def test_plan_convierte_consumo_parcial_a_moneda_original(entorno_contable_aislado):
    """Aplicar NIO 600 de una partida EUR 20 consume EUR 15 a tasa 40."""
    with entorno_contable_aislado.app.app_context():
        database.session.add(Currency(code="EUR", name="Euro", decimals=2, active=True))
        database.session.add(ExchangeRate(origin="EUR", destination="NIO", rate=Decimal("40"), date=OPENED))
        database.session.flush()
        party_id, debit = _seed_item("CLI001", "AR", "NIO-2838", "600")
        _, credit = _seed_item("CLI001", "AR", "EUR-PARTIAL-2838", "-20", "EUR")
        candidates = list_settlement_candidates(
            company="cacao", party_type="customer", party_id=party_id, application_currency="NIO", at_date=OPENED
        )
        plan = plan_open_item_settlement(
            candidates,
            [SettlementSelection(str(debit.id), Decimal("600")), SettlementSelection(str(credit.id), Decimal("600"))],
            application_currency="NIO",
        )
        original = {row.candidate.item.currency: row.original_amount for row in plan.items}
        assert original == {"NIO": Decimal("600"), "EUR": Decimal("15")}
        assert all(row.conversion_difference == 0 for row in plan.items)


@pytest.mark.parametrize(
    "case,party,ledger,items",
    [
        ("OPA-01", "CLI001", "AR", [("sales_invoice", "100", "100", "0"), ("payment_entry", "-100", "100", "0")]),
        ("OPA-02", "PRV001", "AP", [("payment_entry", "-100", "100", "0"), ("purchase_invoice", "100", "100", "0")]),
        ("OPA-03", "CLI001", "AR", [("sales_debit_note", "120", "70", "50"), ("sales_credit_note", "-70", "70", "0")]),
        ("OPA-04", "PRV001", "AP", [("purchase_debit_note", "120", "70", "50"), ("purchase_credit_note", "-70", "70", "0")]),
        ("OPA-18", "CLI001", "AR", [("sales_invoice", "100", "40", "60"), ("payment_entry", "-100", "40", "60")]),
        (
            "OPA-13",
            "PRV001",
            "AP",
            [("purchase_credit_note", "-1000", "800", "200")]
            + [("purchase_invoice", value, value, "0") for value in ("200", "150", "300", "150")],
        ),
        (
            "OPA-14",
            "PRV001",
            "AP",
            [("payment_entry", "-500", "500", "0")]
            + [
                ("purchase_invoice", original, applied, remaining)
                for original, applied, remaining in (("100", "100", "0"), ("200", "200", "0"), ("300", "200", "100"))
            ],
        ),
        (
            "OPA-15",
            "CLI001",
            "AR",
            [("sales_invoice", "500", "500", "0")]
            + [("payment_entry", f"-{value}", value, "0") for value in ("100", "150", "250")],
        ),
    ],
)
def test_conciliacion_uno_a_muchos_conserva_pendientes(entorno_contable_aislado, case, party, ledger, items):
    """Compensa múltiples documentos y conserva exactamente los saldos parciales por partida."""
    with entorno_contable_aislado.app.app_context():
        selected = []
        expected = {}
        for index, (document_type, opening, applied, remaining) in enumerate(items):
            party_id, item = _seed_item(party, ledger, f"{case}-{index}", opening, document_type=document_type)
            selected.append(SettlementSelection(str(item.id), Decimal(applied)))
            expected[str(item.id)] = Decimal(remaining)
        actor_id = str(database.session.execute(select(User.id).where(User.user == "admin")).scalar_one())
        settlement, created = prepare_open_item_settlement(
            company="cacao",
            party_type="customer" if ledger == "AR" else "supplier",
            party_id=party_id,
            application_currency="NIO",
            at_date=OPENED,
            period_id="P2026-05",
            selections=selected,
            application_key=case,
            source_module="sales" if ledger == "AR" else "purchases",
            actor_id=actor_id,
        )
        assert created
        post_open_item_settlement(str(settlement.id), actor_id=actor_id)
        actual = {
            str(row.id): row.unallocated_amount
            for row in database.session.execute(select(ARAPOpenItem).where(ARAPOpenItem.id.in_(expected))).scalars()
        }
        assert actual == expected
        pairs = (
            database.session.execute(
                select(ReconciliationItem).where(
                    ReconciliationItem.reconciliation_id == settlement.id,
                    ReconciliationItem.reference_type == SETTLEMENT_PAIR_REFERENCE,
                )
            )
            .scalars()
            .all()
        )
        assert len(pairs) == len(items) - 1
        assert sum((row.amount for row in pairs), Decimal("0")) == sum((Decimal(row[2]) for row in items[1:]), Decimal("0"))
        marker = database.session.execute(
            select(ReconciliationItem).where(
                ReconciliationItem.reconciliation_id == settlement.id,
                ReconciliationItem.reference_type == "arap_settlement_request",
            )
        ).scalar_one()
        assert marker.target_id is None
        expected_subledger = sum(
            (
                Decimal(remaining) if Decimal(opening) > 0 else -Decimal(remaining)
                for _document_type, opening, _applied, remaining in items
            ),
            Decimal("0"),
        )
        books = (
            database.session.execute(select(Book.id).where(Book.entity == "cacao", Book.status == "activo")).scalars().all()
        )
        for book_id in books:
            gl = database.session.execute(
                select(GLEntry.debit, GLEntry.credit).where(
                    GLEntry.company == "cacao", GLEntry.ledger_id == book_id, GLEntry.party_id == party_id
                )
            ).all()
            subledger = (
                database.session.execute(
                    select(ARAPLedgerBookEntry.book_amount)
                    .join(ARAPLedgerEntry, ARAPLedgerEntry.id == ARAPLedgerBookEntry.ledger_entry_id)
                    .where(ARAPLedgerEntry.party_id == party_id, ARAPLedgerBookEntry.ledger_id == book_id)
                )
                .scalars()
                .all()
            )
            assert sum((Decimal(debit or 0) - Decimal(credit or 0) for debit, credit in gl), Decimal("0")) == (
                expected_subledger if ledger == "AR" else -expected_subledger
            )
            assert sum((Decimal(amount) for amount in subledger), Decimal("0")) == expected_subledger


def test_conciliaciones_sucesivas_conservan_historial(entorno_contable_aislado):
    """Tres aplicaciones sucesivas de las mismas partidas conservan sus movimientos individuales."""
    with entorno_contable_aislado.app.app_context():
        party_id, debit = _seed_item("CLI001", "AR", "SUCCESSIVE-INVOICE", "100")
        _, credit = _seed_item("CLI001", "AR", "SUCCESSIVE-PAYMENT", "-100", document_type="payment_entry")
        actor_id = str(database.session.execute(select(User.id).where(User.user == "admin")).scalar_one())
        identifiers = []
        for amount, remaining in (("30", "70"), ("20", "50"), ("50", "0")):
            operation, created = prepare_open_item_settlement(
                company="cacao",
                party_type="customer",
                party_id=party_id,
                application_currency="NIO",
                at_date=APPLIED,
                period_id="P2026-05",
                selections=(
                    SettlementSelection(str(debit.id), Decimal(amount)),
                    SettlementSelection(str(credit.id), Decimal(amount)),
                ),
                application_key=f"successive-{amount}",
                source_module="sales",
                actor_id=actor_id,
            )
            assert created
            post_open_item_settlement(str(operation.id), actor_id=actor_id)
            identifiers.append(str(operation.id))
            assert debit.unallocated_amount == credit.unallocated_amount == Decimal(remaining)
        assert len(set(identifiers)) == 3
        rows = (
            database.session.execute(
                select(ARAPLedgerEntry).where(
                    ARAPLedgerEntry.voucher_type == "arap_settlement",
                    ARAPLedgerEntry.voucher_id.in_(identifiers),
                    ARAPLedgerEntry.event_type == "allocation",
                )
            )
            .scalars()
            .all()
        )
        assert len(rows) == 6
        assert {str(row.voucher_id) for row in rows} == set(identifiers)
        assert sum((row.document_amount for row in rows if row.document_id == debit.document_id), Decimal("0")) == -100


def test_plan_retroactivo_protege_aplicaciones_posteriores(entorno_contable_aislado):
    """Aplicar 30 sobre un saldo 100 con una aplicación posterior de 80 falla."""
    with entorno_contable_aislado.app.app_context():
        party_id, debit = _seed_item("CLI001", "AR", "INV-HISTORY-2838", "100")
        _, credit = _seed_item("CLI001", "AR", "PAY-HISTORY-2838", "-100", document_type="payment_entry")
        database.session.add(
            ARAPLedgerEntry(
                company="cacao",
                ledger_type="AR",
                party_type="customer",
                party_id=party_id,
                document_type="sales_invoice",
                document_id="INV-HISTORY-2838",
                economic_line_id="INV-HISTORY-2838",
                posting_date=APPLIED,
                event_type="allocation",
                currency="NIO",
                document_amount=Decimal("-80"),
            )
        )
        debit.unallocated_amount = Decimal("20")
        database.session.flush()
        candidates = list_settlement_candidates(
            company="cacao", party_type="customer", party_id=party_id, application_currency="NIO", at_date=OPENED
        )

        def selections(amount):
            """Aplica la misma magnitud a las dos caras."""
            return [SettlementSelection(str(debit.id), Decimal(amount)), SettlementSelection(str(credit.id), Decimal(amount))]

        with pytest.raises(AllocationError, match="operación posterior"):
            plan_open_item_settlement(candidates, selections("30"), application_currency="NIO")
        plan = plan_open_item_settlement(candidates, selections("20"), application_currency="NIO")
        assert plan.total == Decimal("20")
        assert debit.unallocated_amount == Decimal("20")


def test_revalidacion_bloqueada_no_consumira_saldos(entorno_contable_aislado):
    """El plan con período válido conserva las proyecciones hasta contabilizar."""
    with entorno_contable_aislado.app.app_context():
        party_id, debit = _seed_item("CLI001", "AR", "LOCK-INV-2838", "100")
        _, credit = _seed_item("CLI001", "AR", "LOCK-PAY-2838", "-100", document_type="payment_entry")
        selections = [SettlementSelection(str(debit.id), Decimal("40")), SettlementSelection(str(credit.id), Decimal("40"))]
        plan = lock_open_item_settlement_plan(
            company="cacao",
            party_type="customer",
            party_id=party_id,
            application_currency="NIO",
            at_date=OPENED,
            period_id="P2026-05",
            selections=selections,
        )
        assert plan.total == Decimal("40")
        assert debit.unallocated_amount == credit.unallocated_amount == Decimal("100")


@pytest.mark.parametrize("case", ["wrong_period", "closed_period", "stale_balance", "foreign_item"])
def test_revalidacion_bloqueada_rechaza_contexto_obsoleto(entorno_contable_aislado, case):
    """Período, ámbito y proyecciones se comprueban antes de cualquier escritura."""
    with entorno_contable_aislado.app.app_context():
        party_id, debit = _seed_item("CLI001", "AR", "LOCK-INV-2838", "100")
        _, credit = _seed_item("CLI001", "AR", "LOCK-PAY-2838", "-100", document_type="payment_entry")
        period_id = "P2026-05"
        if case == "wrong_period":
            period_id = "OTHER"
        elif case == "closed_period":
            period = database.session.get(AccountingPeriod, period_id)
            period.is_closed = True
            database.session.flush()
        elif case == "stale_balance":
            debit.unallocated_amount = Decimal("80")
            database.session.flush()
        elif case == "foreign_item":
            _, other = _seed_item("PRV001", "AP", "LOCK-OTHER-2838", "-100", document_type="payment_entry")
            credit = other
        selections = [SettlementSelection(str(debit.id), Decimal("40")), SettlementSelection(str(credit.id), Decimal("40"))]
        with pytest.raises(ValueError):
            lock_open_item_settlement_plan(
                company="cacao",
                party_type="customer",
                party_id=party_id,
                application_currency="NIO",
                at_date=OPENED,
                period_id=period_id,
                selections=selections,
            )


def test_servicio_contabiliza_reversa_y_reproduce_la_misma_clave(entorno_contable_aislado):
    """Posting y reversión append-only conservan la partida recuperable e idempotente."""
    with entorno_contable_aislado.app.app_context():
        party_id, invoice = _seed_item("CLI001", "AR", "SET-INV-2838", "100")
        _, payment = _seed_item("CLI001", "AR", "SET-PAY-2838", "-100", document_type="payment_entry")
        actor_id = str(database.session.execute(select(User.id).where(User.user == "admin")).scalar_one())
        selections = (
            SettlementSelection(str(invoice.id), Decimal("100")),
            SettlementSelection(str(payment.id), Decimal("100")),
        )
        reconciliation, created = prepare_open_item_settlement(
            company="cacao",
            party_type="customer",
            party_id=party_id,
            application_currency="NIO",
            at_date=OPENED,
            period_id="P2026-05",
            selections=selections,
            application_key="service-cycle-2838",
            source_module="sales",
            actor_id=actor_id,
        )
        replay, replay_created = prepare_open_item_settlement(
            company="cacao",
            party_type="customer",
            party_id=party_id,
            application_currency="NIO",
            at_date=OPENED,
            period_id="P2026-05",
            selections=selections,
            application_key="service-cycle-2838",
            source_module="sales",
            actor_id=actor_id,
        )
        assert created is True and replay_created is False
        assert replay.id == reconciliation.id
        from cacao_accounting.approval_policy import document_module

        assert document_module("arap_settlement", reconciliation) == "sales"

        posted = post_open_item_settlement(str(reconciliation.id), actor_id=actor_id)
        assert posted.id == reconciliation.id
        assert _reconciliation_status(str(reconciliation.id)) == "reconciled"
        assert invoice.unallocated_amount == Decimal("0")
        assert payment.unallocated_amount == Decimal("0")
        assert (
            database.session.execute(
                select(ReconciliationItem.id).where(
                    ReconciliationItem.reconciliation_id == reconciliation.id,
                    ReconciliationItem.reference_type == SETTLEMENT_PAIR_REFERENCE,
                )
            )
            .scalars()
            .all()
        )
        assert (
            database.session.execute(
                select(ReconciliationItem.id).where(
                    ReconciliationItem.reconciliation_id == reconciliation.id,
                    ReconciliationItem.reference_type == SETTLEMENT_ITEM_REFERENCE,
                    ReconciliationItem.status == "reconciled",
                )
            )
            .scalars()
            .all()
        )

        cancelled = cancel_open_item_settlement(
            str(reconciliation.id),
            actor_id=actor_id,
            reason="Corrección operativa de prueba",
            cancellation_date=OPENED,
        )
        assert cancelled.id == reconciliation.id
        assert _reconciliation_status(str(reconciliation.id)) == "cancelled"
        assert invoice.unallocated_amount == Decimal("100")
        assert payment.unallocated_amount == Decimal("100")
        reversals = (
            database.session.execute(
                select(ARAPLedgerEntry).where(
                    ARAPLedgerEntry.voucher_type == "arap_settlement",
                    ARAPLedgerEntry.voucher_id == reconciliation.id,
                    ARAPLedgerEntry.is_reversal.is_(True),
                )
            )
            .scalars()
            .all()
        )
        assert len(reversals) == 2
        assert {row.event_type for row in reversals} == {"cancellation"}


def test_servicio_postea_y_reversa_el_asiento_cuando_cambian_las_cuentas(entorno_contable_aislado):
    """Dos cuentas de control distintas generan GL por libro y reversión auditable."""
    with entorno_contable_aislado.app.app_context():
        party_id, invoice = _seed_item("CLI001", "AR", "GL-INV-2838", "100")
        _, payment = _seed_item("CLI001", "AR", "GL-PAY-2838", "-100", document_type="payment_entry")
        alt_account = Accounts(
            entity="cacao",
            code="1198",
            name="Cuentas por cobrar alternas",
            classification="asset",
            account_type="receivable",
            currency="NIO",
            group=False,
            active=True,
            enabled=True,
        )
        database.session.add(alt_account)
        database.session.flush()
        payment_opening = database.session.execute(
            select(ARAPLedgerEntry).where(
                ARAPLedgerEntry.document_type == "payment_entry",
                ARAPLedgerEntry.document_id == "GL-PAY-2838",
                ARAPLedgerEntry.event_type == "opening",
            )
        ).scalar_one()
        payment_opening.account_id = str(alt_account.id)
        payment.account_id = str(alt_account.id)
        database.session.execute(
            update(ARAPLedgerBookEntry)
            .where(ARAPLedgerBookEntry.ledger_entry_id == payment_opening.id)
            .values(account_id=str(alt_account.id))
        )
        database.session.execute(
            update(GLEntry)
            .where(GLEntry.voucher_id == payment.document_id)
            .values(account_id=str(alt_account.id), account_code=alt_account.code)
        )
        database.session.flush()
        actor_id = str(database.session.execute(select(User.id).where(User.user == "admin")).scalar_one())
        candidates = list_settlement_candidates(
            company="cacao", party_type="customer", party_id=party_id, application_currency="NIO", at_date=OPENED
        )
        assert all(row.problem is None for row in candidates), candidates
        reconciliation, _created = prepare_open_item_settlement(
            company="cacao",
            party_type="customer",
            party_id=party_id,
            application_currency="NIO",
            at_date=OPENED,
            period_id="P2026-05",
            selections=(
                SettlementSelection(str(invoice.id), Decimal("100")),
                SettlementSelection(str(payment.id), Decimal("100")),
            ),
            application_key="different-controls-2838",
            source_module="accounting",
            actor_id=actor_id,
        )

        post_open_item_settlement(str(reconciliation.id), actor_id=actor_id)
        marker = database.session.execute(
            select(ReconciliationItem).where(
                ReconciliationItem.reconciliation_id == reconciliation.id,
                ReconciliationItem.reference_type == "arap_settlement_request",
            )
        ).scalar_one()
        journal_id = str(marker.target_id)
        assert journal_id
        journal_lines = (
            database.session.execute(
                select(GLEntry).where(GLEntry.voucher_type == "journal_entry", GLEntry.voucher_id == journal_id)
            )
            .scalars()
            .all()
        )
        active_book_ids = {
            str(row)
            for row in database.session.execute(
                select(Book.id).where(Book.entity == "cacao", Book.status == "activo")
            ).scalars()
        }
        assert len(journal_lines) == 2 * len(active_book_ids)
        assert {str(row.account_id) for row in journal_lines} == {str(invoice.account_id), str(alt_account.id)}
        assert {str(row.ledger_id) for row in journal_lines} == active_book_ids

        cancel_open_item_settlement(
            str(reconciliation.id),
            actor_id=actor_id,
            reason="Revisión de cuentas de control",
            cancellation_date=OPENED,
        )
        assert database.session.get(ComprobanteContable, journal_id).status == "cancelled"
        assert invoice.unallocated_amount == Decimal("100")
        assert payment.unallocated_amount == Decimal("100")


@pytest.mark.parametrize("module", ["sales", "purchases", "cash", "accounting"])
def test_formulario_compartido_renderiza_desde_el_modulo_autorizado(entorno_contable_aislado, module):
    """Los cuatro módulos comparten la pantalla y sus controles visibles."""
    from flask_login import login_user

    from cacao_accounting.contabilidad.routes import open_item_settlement

    with entorno_contable_aislado.app.test_request_context(f"/accounting/open-item-settlement?source_module={module}"):
        actor = database.session.execute(select(User).where(User.user == "admin")).scalar_one()
        login_user(actor, force=True)
        html = open_item_settlement()
        assert "Conciliación de partidas abiertas" in html
        assert "Cargar partidas" in html
        assert "Liquidación" in html
        assert "Agregar" in html
        assert "Quitar" in html
        assert "Monto a aplicar" in html
        assert "Conciliar partidas seleccionadas" in html
        assert 'x-data="openItemSettlement()"' in html


def test_endpoint_de_candidatos_revalida_modulo_tercero_y_moneda(entorno_contable_aislado):
    """El endpoint de lectura devuelve solo las partidas del tercero autorizado."""
    from flask_login import login_user

    from cacao_accounting.contabilidad.routes import open_item_settlement_candidates

    with entorno_contable_aislado.app.app_context():
        party_id, _invoice = _seed_item("CLI001", "AR", "API-INV-2838", "100")
        _seed_item("CLI001", "AR", "API-PAY-2838", "-100", document_type="payment_entry")
        actor = database.session.execute(select(User).where(User.user == "admin")).scalar_one()
        with entorno_contable_aislado.app.test_request_context(
            "/accounting/open-item-settlement/candidates",
            method="POST",
            json={
                "source_module": "sales",
                "company": "cacao",
                "party_type": "customer",
                "party_id": party_id,
                "application_currency": "NIO",
                "posting_date": OPENED.isoformat(),
            },
        ):
            login_user(actor, force=True)
            response = open_item_settlement_candidates()
        rows = response.get_json()["rows"]
        assert {row["document_id"] for row in rows["debit"] + rows["credit"]} == {"API-INV-2838", "API-PAY-2838"}
        assert all(row["eligible"] for row in rows["debit"] + rows["credit"])


def test_servicio_rechaza_clave_reutilizada_con_otra_seleccion(entorno_contable_aislado):
    """Una clave de reintento no puede cambiar tercero o importes de selección."""
    with entorno_contable_aislado.app.app_context():
        party_id, invoice = _seed_item("CLI001", "AR", "KEY-INV-2838", "100")
        _, payment = _seed_item("CLI001", "AR", "KEY-PAY-2838", "-100", document_type="payment_entry")
        arguments = {
            "company": "cacao",
            "party_type": "customer",
            "party_id": party_id,
            "application_currency": "NIO",
            "at_date": OPENED,
            "period_id": "P2026-05",
            "source_module": "cash",
            "actor_id": str(database.session.execute(select(User.id).where(User.user == "admin")).scalar_one()),
            "application_key": "immutable-request-2838",
        }
        prepare_open_item_settlement(
            **arguments,
            selections=(
                SettlementSelection(str(invoice.id), Decimal("100")),
                SettlementSelection(str(payment.id), Decimal("100")),
            ),
        )
        with pytest.raises(OpenItemSettlementError, match="clave de idempotencia"):
            prepare_open_item_settlement(
                **arguments,
                selections=(
                    SettlementSelection(str(invoice.id), Decimal("90")),
                    SettlementSelection(str(payment.id), Decimal("90")),
                ),
            )


def test_numeracion_de_conciliacion_y_fallback_sin_secuencia(entorno_contable_aislado):
    """Una serie sin secuencia conserva el identificador interno; al configurarla asigna folio."""
    from flask_login import login_user

    from cacao_accounting.contabilidad.routes import open_item_settlement_detail
    from cacao_accounting.database import NamingSeries, Sequence, SeriesSequenceMap

    with entorno_contable_aislado.app.app_context():
        party_id, debit = _seed_item("CLI001", "AR", "NUMBER-INV", "100")
        _, credit = _seed_item("CLI001", "AR", "NUMBER-PAY", "-100", document_type="payment_entry")
        actor_id = str(database.session.execute(select(User.id).where(User.user == "admin")).scalar_one())
        series = NamingSeries(
            name="Conciliaciones 2838",
            entity_type="arap_settlement",
            company="cacao",
            prefix_template="SET-",
            is_active=True,
            is_default=True,
        )
        database.session.add(series)
        database.session.flush()
        args = dict(
            company="cacao",
            party_type="customer",
            party_id=party_id,
            application_currency="NIO",
            at_date=APPLIED,
            period_id="P2026-05",
            source_module="sales",
            actor_id=actor_id,
            selections=(SettlementSelection(str(debit.id), Decimal("40")), SettlementSelection(str(credit.id), Decimal("40"))),
        )
        fallback, created = prepare_open_item_settlement(application_key="number-fallback", **args)
        assert created and fallback.document_no is None and fallback.id
        sequence = Sequence(
            name="Secuencia conciliaciones 2838", current_value=0, increment=1, padding=5, reset_policy="never"
        )
        database.session.add(sequence)
        database.session.flush()
        database.session.add(SeriesSequenceMap(naming_series_id=series.id, sequence_id=sequence.id, priority=0))
        database.session.flush()
        numbered, created = prepare_open_item_settlement(application_key="number-configured", **args)
        assert created and numbered.document_no == "SET-00001"
        repeated, created = prepare_open_item_settlement(application_key="number-configured", **args)
        assert not created and repeated.document_no == "SET-00001"
        app = entorno_contable_aislado.app
        for operation, expected in ((fallback, str(fallback.id)), (numbered, "SET-00001")):
            with app.test_request_context(f"/accounting/open-item-settlement/{operation.id}?source_module=sales"):
                login_user(database.session.get(User, actor_id), force=True)
                assert expected in open_item_settlement_detail(str(operation.id))


def _assert_unapplication_cannot_be_cancelled(request, items, actor_id, *, via_route=True):
    """Rechaza la reversión directa y por aprobación sin alterar evidencia ni saldos."""
    from cacao_accounting.approval_engine import ApprovalEngine

    def snapshot():
        return (
            _reconciliation_status(str(request.id)),
            tuple((item.id, item.unallocated_amount) for item in items),
            tuple(
                database.session.execute(
                    select(ARAPLedgerEntry.id, ARAPLedgerEntry.document_amount, ARAPLedgerEntry.is_cancelled).order_by(
                        ARAPLedgerEntry.id
                    )
                ).all()
            ),
            tuple(
                database.session.execute(
                    select(ARAPLedgerBookEntry.id, ARAPLedgerBookEntry.book_amount).order_by(ARAPLedgerBookEntry.id)
                ).all()
            ),
            tuple(
                database.session.execute(
                    select(GLEntry.id, GLEntry.debit, GLEntry.credit, GLEntry.is_cancelled).order_by(GLEntry.id)
                ).all()
            ),
            tuple(
                database.session.execute(
                    select(DocumentRelation.id, DocumentRelation.status).order_by(DocumentRelation.id)
                ).all()
            ),
        )

    before = snapshot()
    with pytest.raises(OpenItemSettlementError, match="No se puede revertir una desaplicación contabilizada"):
        cancel_open_item_settlement(str(request.id), actor_id=actor_id, reason="Corrección", cancellation_date=APPLIED)
    assert snapshot() == before
    with pytest.raises(OpenItemSettlementError, match="No se puede revertir una desaplicación contabilizada"):
        ApprovalEngine._execute_cancel(
            "arap_settlement", request, database.session.get(User, actor_id), reason="Corrección", cancellation_date=APPLIED
        )
    assert snapshot() == before
    if via_route:
        from flask import current_app, get_flashed_messages
        from flask_login import login_user

        from cacao_accounting.contabilidad.routes import cancel_open_item_settlement_route, open_item_settlement_detail

        identifier = str(request.id)
        source = "sales" if request.recon_type == "AR" else "purchases"
        database.session.commit()
        with current_app.test_request_context(f"/accounting/open-item-settlement/{identifier}?source_module={source}"):
            login_user(database.session.get(User, actor_id), force=True)
            assert "Revertir conciliación" not in open_item_settlement_detail(identifier)
        with current_app.test_request_context(
            f"/accounting/open-item-settlement/{identifier}/cancel",
            method="POST",
            data={"source_module": source, "reason": "Corrección", "cancellation_date": APPLIED.isoformat()},
        ):
            login_user(database.session.get(User, actor_id), force=True)
            response = cancel_open_item_settlement_route(identifier)
            assert response.status_code == 302
            assert any("No se puede revertir una desaplicación contabilizada" in message for message in get_flashed_messages())
        assert snapshot() == before


@pytest.mark.parametrize("ledger_type", ["AR", "AP"])
def test_desaplicar_una_factura_libera_pago_y_factura(entorno_contable_aislado, ledger_type):
    """Desaplicar una referencia conserva el pago y el importe de otra factura."""
    from cacao_accounting.contabilidad.arap_ledger_service import post_payment_application_ar_ap
    from cacao_accounting.contabilidad.payment_unapplication_service import (
        PaymentUnapplicationError,
        prepare_payment_unapplication,
    )
    from cacao_accounting.database import PaymentReference
    from cacao_accounting.document_flow.service import create_document_relation
    from cacao_accounting.internal_control_service import payment_reconciliation_transition

    with entorno_contable_aislado.app.app_context():
        party_code = "CLI001" if ledger_type == "AR" else "PRV001"
        document_type = "sales_invoice" if ledger_type == "AR" else "purchase_invoice"
        _, invoice_a = _seed_item(party_code, ledger_type, f"UNAPPLY-A-{ledger_type}", "100")
        _, invoice_b = _seed_item(party_code, ledger_type, f"UNAPPLY-B-{ledger_type}", "100")
        _, payment_item = _seed_item(
            party_code, ledger_type, f"UNAPPLY-P-{ledger_type}", "-200", document_type="payment_entry"
        )
        database.session.execute(
            update(PaymentEntry).where(PaymentEntry.id == payment_item.document_id).values(paid_amount=200)
        )
        database.session.expire_all()
        payment = database.session.get(PaymentEntry, payment_item.document_id)
        references = []
        for invoice in (invoice_a, invoice_b):
            model = SalesInvoice if ledger_type == "AR" else PurchaseInvoice
            document = database.session.get(model, invoice.document_id)
            reference = PaymentReference(
                payment_id=payment.id,
                reference_type=document_type,
                flow_source_type=document_type,
                reference_id=document.id,
                allocated_amount=Decimal("100"),
                payment_amount=Decimal("100"),
            )
            with payment_reconciliation_transition(payment):
                database.session.add(reference)
                database.session.flush()
                create_document_relation(
                    source_type=document_type,
                    source_id=document.id,
                    source_item_id=None,
                    target_type="payment_entry",
                    target_id=payment.id,
                    target_item_id=reference.id,
                    qty=Decimal("1"),
                    rate=Decimal("100"),
                    amount=Decimal("100"),
                )
            post_payment_application_ar_ap(
                payment,
                document,
                document_amount=Decimal("100"),
                payment_amount=Decimal("100"),
                allocation_date=APPLIED,
                reference_type=document_type,
            )
            references.append(reference)
        actor_id = str(database.session.execute(select(User.id).where(User.user == "admin")).scalar_one())
        payment_gl_before = [
            (row.id, row.debit, row.credit, row.is_cancelled)
            for row in database.session.execute(
                select(GLEntry)
                .where(GLEntry.voucher_type == "payment_entry", GLEntry.voucher_id == payment.id)
                .order_by(GLEntry.id)
            ).scalars()
        ]
        request = prepare_payment_unapplication(
            str(references[0].id),
            company="cacao",
            party_type=payment.party_type,
            effective_date=APPLIED,
            actor_id=actor_id,
            reason="Aplicación equivocada",
            source_module="sales" if ledger_type == "AR" else "purchases",
        )
        request_args = dict(
            company="cacao",
            party_type=payment.party_type,
            effective_date=APPLIED,
            actor_id=actor_id,
            reason="Aplicación equivocada",
            source_module="sales" if ledger_type == "AR" else "purchases",
        )
        assert prepare_payment_unapplication(str(references[0].id), **request_args).id == request.id
        with pytest.raises(PaymentUnapplicationError, match="otros datos"):
            prepare_payment_unapplication(str(references[0].id), **{**request_args, "reason": "Otro motivo"})
        with pytest.raises(PaymentUnapplicationError):
            prepare_payment_unapplication(str(references[0].id), **{**request_args, "source_module": "banking"})
        with pytest.raises(PaymentUnapplicationError):
            prepare_payment_unapplication("referencia-inexistente", **request_args)
        assert invoice_a.unallocated_amount == Decimal("0")
        post_open_item_settlement(str(request.id), actor_id=actor_id)
        post_open_item_settlement(str(request.id), actor_id=actor_id)
        reversals = (
            database.session.execute(
                select(ARAPLedgerEntry).where(
                    ARAPLedgerEntry.voucher_type == "payment_unapplication",
                    ARAPLedgerEntry.voucher_id == references[0].id,
                )
            )
            .scalars()
            .all()
        )
        assert len(reversals) == 2
        assert database.session.get(ARAPOpenItem, invoice_a.id).unallocated_amount == Decimal("100")
        assert database.session.get(ARAPOpenItem, invoice_b.id).unallocated_amount == Decimal("0")
        assert database.session.get(ARAPOpenItem, payment_item.id).unallocated_amount == Decimal("100")
        assert payment.docstatus == 1
        assert payment.unallocated_amount == Decimal("100")
        _assert_unapplication_cannot_be_cancelled(request, (invoice_a, invoice_b, payment_item), actor_id)
        payment_gl_after = [
            (row.id, row.debit, row.credit, row.is_cancelled)
            for row in database.session.execute(
                select(GLEntry)
                .where(GLEntry.voucher_type == "payment_entry", GLEntry.voucher_id == payment.id)
                .order_by(GLEntry.id)
            ).scalars()
        ]
        assert payment_gl_after == payment_gl_before
        reconciliation, _ = prepare_open_item_settlement(
            company="cacao",
            party_type=payment.party_type,
            party_id=payment.party_id,
            application_currency="NIO",
            at_date=APPLIED,
            period_id="P2026-05",
            application_key=f"reapply-{ledger_type}",
            source_module="sales" if ledger_type == "AR" else "purchases",
            actor_id=actor_id,
            selections=(
                SettlementSelection(str(invoice_a.id), Decimal("40")),
                SettlementSelection(str(payment_item.id), Decimal("40")),
            ),
        )
        post_open_item_settlement(str(reconciliation.id), actor_id=actor_id)
        assert database.session.get(ARAPOpenItem, invoice_a.id).unallocated_amount == Decimal("60")
        assert database.session.get(ARAPOpenItem, payment_item.id).unallocated_amount == Decimal("60")


@pytest.mark.parametrize("ledger_type", ["AR", "AP"])
def test_desaplicacion_accesible_desde_ar_ap(entorno_contable_aislado, ledger_type):
    """El flujo HTTP desaplica sin exigir acceso al módulo de bancos."""
    from flask_login import login_user

    from cacao_accounting.contabilidad.arap_ledger_service import post_payment_application_ar_ap
    from cacao_accounting.contabilidad.routes import payment_unapplication
    from cacao_accounting.database import Modules, PaymentReference, Roles, RolesAccess, RolesUser, UserCompanyAccess
    from cacao_accounting.document_flow.service import create_document_relation
    from cacao_accounting.internal_control_service import payment_reconciliation_transition

    app = entorno_contable_aislado.app
    with app.app_context():
        party_code = "CLI001" if ledger_type == "AR" else "PRV001"
        document_type = "sales_invoice" if ledger_type == "AR" else "purchase_invoice"
        source_module = "sales" if ledger_type == "AR" else "purchases"
        _, item = _seed_item(party_code, ledger_type, f"HTTP-UN-INV-{ledger_type}", "100")
        _, open_payment = _seed_item(
            party_code, ledger_type, f"HTTP-UN-PAY-{ledger_type}", "-100", document_type="payment_entry"
        )
        database.session.execute(
            update(PaymentEntry).where(PaymentEntry.id == open_payment.document_id).values(paid_amount=100)
        )
        database.session.expire_all()
        payment = database.session.get(PaymentEntry, open_payment.document_id)
        invoice = database.session.get(SalesInvoice if ledger_type == "AR" else PurchaseInvoice, item.document_id)
        reference = PaymentReference(
            payment_id=payment.id,
            reference_type=document_type,
            flow_source_type=document_type,
            reference_id=invoice.id,
            allocated_amount=Decimal("100"),
            payment_amount=Decimal("100"),
            allocation_date=APPLIED,
            currency="NIO",
        )
        with payment_reconciliation_transition(payment):
            database.session.add(reference)
            database.session.flush()
            create_document_relation(
                source_type=document_type,
                source_id=invoice.id,
                source_item_id=None,
                target_type="payment_entry",
                target_id=payment.id,
                target_item_id=reference.id,
                qty=Decimal("1"),
                rate=Decimal("100"),
                amount=Decimal("100"),
            )
        post_payment_application_ar_ap(
            payment,
            invoice,
            document_amount=Decimal("100"),
            payment_amount=Decimal("100"),
            allocation_date=APPLIED,
            reference_type=document_type,
        )
        role = Roles(name=f"arap-unapply-{ledger_type}", note="Desaplicación AR/AP")
        actor = User(user=f"arap_unapply_{ledger_type}", name="AR/AP", password=b"unused", active=True, company="cacao")
        database.session.add_all([role, actor])
        database.session.flush()
        module_id = database.session.execute(select(Modules.id).where(Modules.module == source_module)).scalar_one()
        database.session.add_all(
            [
                RolesAccess(rol_id=role.id, module_id=module_id, access=True, view=True, set_null=True, approve=True),
                RolesUser(user_id=actor.id, role_id=role.id, active=True),
                UserCompanyAccess(user_id=actor.id, company_code="cacao"),
            ]
        )
        database.session.flush()
        with app.test_request_context(f"/accounting/payment-unapplication?source_module={source_module}&company=cacao"):
            login_user(actor, force=True)
            assert invoice.id in payment_unapplication()
        with app.test_request_context(
            "/accounting/payment-unapplication",
            method="POST",
            data={
                "source_module": source_module,
                "company": "cacao",
                "reference_id": reference.id,
                "effective_date": APPLIED.isoformat(),
                "reason": "Corrección",
            },
        ):
            login_user(actor, force=True)
            response = payment_unapplication()
        assert response.status_code == 302
        assert database.session.get(ARAPOpenItem, item.id).unallocated_amount == Decimal("100")
        assert database.session.get(ARAPOpenItem, open_payment.id).unallocated_amount == Decimal("100")


def test_desaplicacion_espera_aprobacion_independiente(entorno_contable_aislado, monkeypatch):
    """Cuatro ojos conserva saldos hasta que otra persona aprueba la solicitud."""
    from flask_login import login_user

    from cacao_accounting.approval_engine import ApprovalEngine
    from cacao_accounting.contabilidad.arap_ledger_service import post_payment_application_ar_ap
    from cacao_accounting.contabilidad.payment_unapplication_service import prepare_payment_unapplication
    from cacao_accounting.database import ApprovalMatrix, ApprovalRequest, CacaoConfig, PaymentReference, UserCompanyAccess
    from cacao_accounting.document_flow.service import create_document_relation
    from cacao_accounting.internal_control_service import payment_reconciliation_transition

    app = entorno_contable_aislado.app
    monkeypatch.setitem(app.config, "MODO_ESCRITORIO", False)
    with app.app_context():
        _, invoice_item = _seed_item("CLI001", "AR", "APPROVE-UN-INV", "100")
        _, payment_item = _seed_item("CLI001", "AR", "APPROVE-UN-PAY", "-100", document_type="payment_entry")
        database.session.execute(
            update(PaymentEntry).where(PaymentEntry.id == payment_item.document_id).values(paid_amount=100)
        )
        database.session.expire_all()
        payment = database.session.get(PaymentEntry, payment_item.document_id)
        invoice = database.session.get(SalesInvoice, invoice_item.document_id)
        reference = PaymentReference(
            payment_id=payment.id,
            reference_type="sales_invoice",
            flow_source_type="sales_invoice",
            reference_id=invoice.id,
            allocated_amount=Decimal("100"),
            payment_amount=Decimal("100"),
        )
        with payment_reconciliation_transition(payment):
            database.session.add(reference)
            database.session.flush()
            create_document_relation(
                source_type="sales_invoice",
                source_id=invoice.id,
                source_item_id=None,
                target_type="payment_entry",
                target_id=payment.id,
                target_item_id=reference.id,
                qty=Decimal("1"),
                rate=Decimal("100"),
                amount=Decimal("100"),
            )
        post_payment_application_ar_ap(
            payment,
            invoice,
            document_amount=Decimal("100"),
            payment_amount=Decimal("100"),
            allocation_date=APPLIED,
            reference_type="sales_invoice",
        )
        creator = database.session.execute(select(User).where(User.user == "admin")).scalar_one()
        reviewer = User(
            user="unapply_reviewer", name="Revisor", password=b"unused", active=True, classification="admin", company="cacao"
        )
        database.session.add(reviewer)
        database.session.flush()
        for actor in (creator, reviewer):
            if (
                database.session.execute(
                    select(UserCompanyAccess.id).where(
                        UserCompanyAccess.user_id == actor.id, UserCompanyAccess.company_code == "cacao"
                    )
                ).scalar_one_or_none()
                is None
            ):
                database.session.add(UserCompanyAccess(user_id=actor.id, company_code="cacao"))
        database.session.add_all(
            [
                CacaoConfig(key="approval_engine_enabled_cacao", value="true"),
                CacaoConfig(key="approval_require_different_approver_cacao", value="true"),
                ApprovalMatrix(
                    company_id="cacao",
                    document_type="arap_settlement",
                    min_amount=Decimal("0"),
                    approval_level=1,
                    enabled=True,
                ),
            ]
        )
        database.session.flush()
        with app.test_request_context("/"):
            login_user(creator, force=True)
            draft = prepare_payment_unapplication(
                str(reference.id),
                company="cacao",
                party_type="customer",
                effective_date=APPLIED,
                actor_id=str(creator.id),
                reason="Corrección",
                source_module="sales",
            )
            request = ApprovalEngine.request_approval(draft, actor=creator)
            assert request is not None
            assert ApprovalEngine.get_document_amount(draft) == Decimal("100")
            assert not ApprovalEngine.can_approve(draft, creator, request)
            assert invoice_item.unallocated_amount == Decimal("0")
            assert payment_item.unallocated_amount == Decimal("0")
            login_user(reviewer, force=True)
            assert ApprovalEngine.approve(draft, reviewer, request=request)
        assert invoice_item.unallocated_amount == Decimal("100")
        assert payment_item.unallocated_amount == Decimal("100")
        with app.test_request_context("/"):
            login_user(creator, force=True)
            with pytest.raises(OpenItemSettlementError, match="No se puede revertir una desaplicación contabilizada"):
                ApprovalEngine.request_cancellation(
                    draft, reason="Reversión inválida", cancellation_date=APPLIED, actor=creator
                )
            assert (
                database.session.execute(
                    select(ApprovalRequest.id).where(
                        ApprovalRequest.document_type == "cancel_arap_settlement", ApprovalRequest.document_id == draft.id
                    )
                ).first()
                is None
            )
        assert _reconciliation_status(str(draft.id)) == "reconciled"
        assert invoice_item.unallocated_amount == Decimal("100")
        assert payment_item.unallocated_amount == Decimal("100")


@pytest.mark.parametrize("ledger_type", ["AR", "AP"])
@pytest.mark.parametrize("with_approval", [False, True])
def test_desaplicar_factura_de_conciliacion_uno_a_muchos(entorno_contable_aislado, ledger_type, with_approval, monkeypatch):
    """Se libera solo el par elegido y se conservan las demás aplicaciones."""
    from flask_login import login_user

    from cacao_accounting.contabilidad.payment_unapplication_service import prepare_payment_unapplication
    from cacao_accounting.contabilidad.routes import payment_unapplication

    with entorno_contable_aislado.app.app_context():
        party_code = "CLI001" if ledger_type == "AR" else "PRV001"
        source_module = "sales" if ledger_type == "AR" else "purchases"
        party_type = "customer" if ledger_type == "AR" else "supplier"
        party_id, invoice_a = _seed_item(party_code, ledger_type, f"PAIR-A-{ledger_type}", "40")
        _, invoice_b = _seed_item(party_code, ledger_type, f"PAIR-B-{ledger_type}", "60")
        _, payment = _seed_item(party_code, ledger_type, f"PAIR-P-{ledger_type}", "-100", document_type="payment_entry")
        actor_id = str(database.session.execute(select(User.id).where(User.user == "admin")).scalar_one())
        settlement, _ = prepare_open_item_settlement(
            company="cacao",
            party_type=party_type,
            party_id=party_id,
            application_currency="NIO",
            at_date=APPLIED,
            period_id="P2026-05",
            application_key=f"pair-original-{ledger_type}",
            source_module=source_module,
            actor_id=actor_id,
            selections=(
                SettlementSelection(str(invoice_a.id), Decimal("40")),
                SettlementSelection(str(invoice_b.id), Decimal("60")),
                SettlementSelection(str(payment.id), Decimal("100")),
            ),
        )
        post_open_item_settlement(str(settlement.id), actor_id=actor_id)
        pair = database.session.execute(
            select(ReconciliationItem).where(
                ReconciliationItem.reconciliation_id == settlement.id,
                ReconciliationItem.reference_type == SETTLEMENT_PAIR_REFERENCE,
                (ReconciliationItem.source_id == invoice_a.id) | (ReconciliationItem.target_id == invoice_a.id),
            )
        ).scalar_one()
        with entorno_contable_aislado.app.test_request_context(
            f"/accounting/payment-unapplication?source_module={source_module}&company=cacao"
        ):
            login_user(database.session.get(User, actor_id), force=True)
            assert invoice_a.document_id in payment_unapplication()
        request = prepare_payment_unapplication(
            str(pair.id),
            company="cacao",
            party_type=party_type,
            effective_date=APPLIED,
            actor_id=actor_id,
            reason="Factura equivocada",
            source_module=source_module,
            kind="pair",
        )
        if with_approval:
            from cacao_accounting.approval_engine import ApprovalEngine
            from cacao_accounting.database import ApprovalMatrix, CacaoConfig, UserCompanyAccess

            monkeypatch.setitem(entorno_contable_aislado.app.config, "MODO_ESCRITORIO", False)
            creator = database.session.get(User, actor_id)
            reviewer = User(
                user=f"pair_reviewer_{ledger_type}",
                name="Revisor",
                password=b"unused",
                active=True,
                classification="admin",
                company="cacao",
            )
            database.session.add(reviewer)
            database.session.flush()
            for user in (creator, reviewer):
                if (
                    database.session.execute(
                        select(UserCompanyAccess.id).where(
                            UserCompanyAccess.user_id == user.id, UserCompanyAccess.company_code == "cacao"
                        )
                    ).scalar_one_or_none()
                    is None
                ):
                    database.session.add(UserCompanyAccess(user_id=user.id, company_code="cacao"))
            database.session.add_all(
                [
                    CacaoConfig(key="approval_engine_enabled_cacao", value="true"),
                    CacaoConfig(key="approval_require_different_approver_cacao", value="true"),
                    ApprovalMatrix(
                        company_id="cacao",
                        document_type="arap_settlement",
                        min_amount=Decimal("0"),
                        approval_level=1,
                        enabled=True,
                    ),
                ]
            )
            database.session.flush()
            with entorno_contable_aislado.app.test_request_context("/"):
                login_user(creator, force=True)
                approval = ApprovalEngine.request_approval(request, actor=creator)
                assert approval is not None and not ApprovalEngine.can_approve(request, creator, approval)
                assert invoice_a.unallocated_amount == Decimal("0")
                login_user(reviewer, force=True)
                assert ApprovalEngine.approve(request, reviewer, request=approval)
        else:
            post_open_item_settlement(str(request.id), actor_id=actor_id)
            post_open_item_settlement(str(request.id), actor_id=actor_id)
        assert invoice_a.unallocated_amount == Decimal("40")
        assert invoice_b.unallocated_amount == Decimal("0")
        assert payment.unallocated_amount == Decimal("40")
        assert _reconciliation_status(str(settlement.id)) == "cancelled"
        _assert_unapplication_cannot_be_cancelled(request, (invoice_a, invoice_b, payment), actor_id)
        if with_approval:
            with entorno_contable_aislado.app.test_request_context("/"):
                login_user(creator, force=True)
                with pytest.raises(OpenItemSettlementError, match="No se puede revertir una desaplicación contabilizada"):
                    ApprovalEngine.request_cancellation(
                        request, reason="Reversión inválida", cancellation_date=APPLIED, actor=creator
                    )
            assert _reconciliation_status(str(request.id)) == "reconciled"
            assert invoice_a.unallocated_amount == Decimal("40")
            assert invoice_b.unallocated_amount == Decimal("0")
            assert payment.unallocated_amount == Decimal("40")


def test_desaplicacion_de_par_falla_atomicamente_al_reaplicar(entorno_contable_aislado_o_postgresql, monkeypatch):
    """Un fallo al restaurar el otro par revierte la operación completa."""
    from cacao_accounting.contabilidad import arap_settlement_service
    from cacao_accounting.contabilidad.payment_unapplication_service import prepare_payment_unapplication

    with entorno_contable_aislado_o_postgresql.app.app_context():
        party_id, invoice_a = _seed_item("CLI001", "AR", "ROLLBACK-PAIR-A", "40")
        _, invoice_b = _seed_item("CLI001", "AR", "ROLLBACK-PAIR-B", "60")
        _, payment = _seed_item("CLI001", "AR", "ROLLBACK-PAIR-P", "-100", document_type="payment_entry")
        actor_id = str(database.session.execute(select(User.id).where(User.user == "admin")).scalar_one())
        settlement, _created = prepare_open_item_settlement(
            company="cacao",
            party_type="customer",
            party_id=party_id,
            application_currency="NIO",
            at_date=APPLIED,
            period_id="P2026-05",
            application_key="rollback-parent",
            source_module="sales",
            actor_id=actor_id,
            selections=(
                SettlementSelection(str(invoice_a.id), Decimal("40")),
                SettlementSelection(str(invoice_b.id), Decimal("60")),
                SettlementSelection(str(payment.id), Decimal("100")),
            ),
        )
        post_open_item_settlement(str(settlement.id), actor_id=actor_id)
        pair = database.session.execute(
            select(ReconciliationItem).where(
                ReconciliationItem.reconciliation_id == settlement.id,
                ReconciliationItem.reference_type == SETTLEMENT_PAIR_REFERENCE,
                (ReconciliationItem.source_id == invoice_a.id) | (ReconciliationItem.target_id == invoice_a.id),
            )
        ).scalar_one()
        request = prepare_payment_unapplication(
            str(pair.id),
            company="cacao",
            party_type="customer",
            effective_date=APPLIED,
            actor_id=actor_id,
            reason="Factura equivocada",
            source_module="sales",
            kind="pair",
        )
        database.session.commit()
        request_id, original_id = str(request.id), str(settlement.id)
        item_ids = [str(invoice_a.id), str(invoice_b.id), str(payment.id)]

        def fail_reapplication(*_args, **_kwargs):
            raise ValueError("fallo de contabilización simulado")

        monkeypatch.setattr(arap_settlement_service, "post_open_item_settlement", fail_reapplication)
        with pytest.raises(ValueError, match="fallo de contabilización simulado"):
            post_open_item_settlement(request_id, actor_id=actor_id)
        database.session.rollback()
        assert _reconciliation_status(original_id) == "reconciled"
        assert _reconciliation_status(request_id) == "draft"
        assert all(database.session.get(ARAPOpenItem, item_id).unallocated_amount == 0 for item_id in item_ids)


def test_desaplicar_un_par_de_conciliacion_muchos_a_muchos(entorno_contable_aislado):
    """Una conciliación N:N conserva todos los pares distintos al seleccionado."""
    from cacao_accounting.contabilidad.payment_unapplication_service import (
        PaymentUnapplicationError,
        prepare_payment_unapplication,
    )
    from cacao_accounting.contabilidad.settlement_pair_unapplication import load_settlement_payment_pair

    with entorno_contable_aislado.app.app_context():
        party_id, invoice_a = _seed_item("CLI001", "AR", "MANY-INV-A", "100")
        _, invoice_b = _seed_item("CLI001", "AR", "MANY-INV-B", "100")
        _, payment_a = _seed_item("CLI001", "AR", "MANY-PAY-A", "-100", document_type="payment_entry")
        _, payment_b = _seed_item("CLI001", "AR", "MANY-PAY-B", "-100", document_type="payment_entry")
        actor_id = str(database.session.execute(select(User.id).where(User.user == "admin")).scalar_one())
        settlement, _created = prepare_open_item_settlement(
            company="cacao",
            party_type="customer",
            party_id=party_id,
            application_currency="NIO",
            at_date=APPLIED,
            period_id="P2026-05",
            application_key="many-to-many-original",
            source_module="sales",
            actor_id=actor_id,
            selections=tuple(
                SettlementSelection(str(item.id), Decimal("100")) for item in (invoice_a, invoice_b, payment_a, payment_b)
            ),
        )
        post_open_item_settlement(str(settlement.id), actor_id=actor_id)
        pair = database.session.execute(
            select(ReconciliationItem).where(
                ReconciliationItem.reconciliation_id == settlement.id,
                ReconciliationItem.reference_type == SETTLEMENT_PAIR_REFERENCE,
                (ReconciliationItem.source_id == invoice_a.id) | (ReconciliationItem.target_id == invoice_a.id),
            )
        ).scalar_one()
        with pytest.raises(PaymentUnapplicationError):
            load_settlement_payment_pair(str(pair.id), "empresa-ajena", "customer")
        with pytest.raises(PaymentUnapplicationError):
            load_settlement_payment_pair(str(pair.id), "cacao", "supplier")
        selected_payment = payment_a if str(payment_a.id) in {str(pair.source_id), str(pair.target_id)} else payment_b
        other_payment = payment_b if selected_payment.id == payment_a.id else payment_a
        pair_id, invoice_id, payment_id = str(pair.id), str(invoice_a.id), str(selected_payment.document_id)
        # Legacy data may contain a pair with inconsistent parties, document
        # types, or a cancelled payment. None may be unapplied as valid.
        for model, identifier, values in (
            (ARAPOpenItem, invoice_id, {"party_type": "supplier"}),
            (ARAPOpenItem, invoice_id, {"document_type": "purchase_invoice"}),
            (PaymentEntry, payment_id, {"docstatus": 2}),
        ):
            with database.session.begin_nested() as savepoint:
                database.session.execute(update(model).where(model.id == identifier).values(**values))
                database.session.expire_all()
                with pytest.raises(PaymentUnapplicationError):
                    load_settlement_payment_pair(pair_id, "cacao", "customer")
                savepoint.rollback()
            database.session.expire_all()
        request = prepare_payment_unapplication(
            str(pair.id),
            company="cacao",
            party_type="customer",
            effective_date=APPLIED,
            actor_id=actor_id,
            reason="Factura equivocada",
            source_module="sales",
            kind="pair",
        )
        post_open_item_settlement(str(request.id), actor_id=actor_id)
        with pytest.raises(PaymentUnapplicationError):
            load_settlement_payment_pair(str(pair.id), "cacao", "customer")
        assert invoice_a.unallocated_amount == Decimal("100")
        assert selected_payment.unallocated_amount == Decimal("100")
        assert invoice_b.unallocated_amount == Decimal("0")
        assert other_payment.unallocated_amount == Decimal("0")


@pytest.mark.parametrize("amount", ["0", "-1", "NaN", "Infinity", "1.001", "101"])
def test_plan_rechaza_importes_invalidos_sin_consumir_partidas(entorno_contable_aislado, amount):
    """Un importe inválido o excesivo no cambia saldos ni produce un plan."""
    with entorno_contable_aislado.app.app_context():
        party_id, debit = _seed_item("CLI001", "AR", "DEBIT-2838", "100")
        _, credit = _seed_item("CLI001", "AR", "CREDIT-2838", "-100")
        candidates = list_settlement_candidates(
            company="cacao", party_type="customer", party_id=party_id, application_currency="NIO", at_date=OPENED
        )
        with pytest.raises(AllocationError):
            plan_open_item_settlement(
                candidates,
                [SettlementSelection(str(debit.id), Decimal(amount)), SettlementSelection(str(credit.id), Decimal("1"))],
                application_currency="NIO",
            )
        assert debit.unallocated_amount == Decimal("100")
        assert credit.unallocated_amount == Decimal("100")


@pytest.mark.parametrize("case", ["duplicate", "unbalanced", "one_side", "unknown"])
def test_plan_rechaza_seleccion_no_balanceada_o_invalida(entorno_contable_aislado, case):
    """No admite repetidos, IDs ajenos, un solo signo ni diferencias de usuario."""
    with entorno_contable_aislado.app.app_context():
        party_id, debit = _seed_item("CLI001", "AR", "DEBIT-2838", "100")
        _, credit = _seed_item("CLI001", "AR", "CREDIT-2838", "-100")
        candidates = list_settlement_candidates(
            company="cacao", party_type="customer", party_id=party_id, application_currency="NIO", at_date=OPENED
        )
        selected = [SettlementSelection(str(debit.id), Decimal("100"))]
        match case:
            case "duplicate":
                selected.append(SettlementSelection(str(debit.id), Decimal("100")))
            case "unbalanced":
                selected.append(SettlementSelection(str(credit.id), Decimal("99.99")))
            case "unknown":
                selected.append(SettlementSelection("unknown", Decimal("100")))
        with pytest.raises(AllocationError):
            plan_open_item_settlement(candidates, selected, application_currency="NIO")
