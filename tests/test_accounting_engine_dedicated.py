# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#1840: suite dedicada de settlement, snapshots y posteo GL del motor contable."""

from __future__ import annotations

import json
from datetime import date, datetime
from decimal import Decimal
from hashlib import sha256
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import select

import cacao_accounting.accounting_engine.snapshots.serializer as serializer_module
from cacao_accounting.accounting_engine.common.context import (
    AccountingReferences,
    CalculationContext,
    FiscalResult,
    ItemContext,
    JournalEntryLineProforma,
    JournalEntryProforma,
    SettlementResult,
    TaxRuleContext,
)
from cacao_accounting.accounting_engine.gl_posting_builder import post_proforma_to_gl
from cacao_accounting.accounting_engine.snapshots.serializer import SnapshotSerializer
from cacao_accounting.accounting_engine.settlement.engine import PaymentReferenceOptions, SettlementEngine, SettlementOptions
from cacao_accounting.contabilidad.posting import PostingError
from cacao_accounting.database import Accounts, Book, GLEntry, Party, SalesInvoice, User, database
from cacao_accounting.internal_control_service import audit_actor

FECHA = date(2026, 5, 15)


def _contexto(*, moneda: str = "NIO", company_currency: str = "NIO") -> CalculationContext:
    """Contexto representativo de una venta confirmada con una línea de 100."""
    return CalculationContext(
        company_id="cacao",
        document_type="sales_invoice",
        event_type="confirmed",
        transaction_direction="sales",
        transaction_date=FECHA,
        posting_date=FECHA,
        party_type="customer",
        party_id="cliente-1",
        currency=moneda,
        company_currency=company_currency,
        items=[
            ItemContext(
                line_id="LINE-1",
                item_id="ART01",
                description="Servicio de prueba",
                quantity=Decimal("1"),
                unit_price=Decimal("100"),
                gross_amount=Decimal("100"),
                net_amount=Decimal("100"),
                item_type="service",
            )
        ],
        references=AccountingReferences(party_account="CXC-1", income_account="ING-1"),
    )


def _retencion(rate: Decimal) -> TaxRuleContext:
    """Regla de retención proporcional reconocida al pagar."""
    return TaxRuleContext(
        rule_id="WHT-1",
        name="Retención",
        concept="withholding_tax",
        tax_type="withholding",
        calculation_method="percentage",
        rate=rate,
        recognition_event="payment",
        accounting_treatment="withholding",
    )


def test_settlement_rechaza_un_monto_no_positivo():
    """Un settlement de cero no puede postearse aunque no haya retenciones."""
    resultado = SettlementEngine().calculate(Decimal("100"), Decimal("100"), Decimal("0"), [])

    assert resultado.errors
    assert "greater than zero" in resultado.errors[0]
    assert resultado.cash_amount == Decimal("0")


def test_referencia_de_pago_separa_tasa_historica_y_tasa_de_liquidacion(entorno_contable):
    """La aplicación USD conserva su valor histórico y registra el efectivo NIO real."""
    with entorno_contable.app.app_context():
        options = PaymentReferenceOptions(
            document_currency="USD",
            payment_currency="NIO",
            base_currency="NIO",
            document_rate=Decimal("36"),
            payment_rate=Decimal("1"),
            cross_rate=Decimal("37"),
            declared_cross_rate=Decimal("37"),
        )
        result = SettlementEngine().calculate_payment_reference(
            Decimal("100"), Decimal("0"), Decimal("0"), Decimal("0"), options
        )

    assert result.payment_amount == Decimal("3700")
    assert result.base.allocated == Decimal("3600")
    assert result.base.payment == Decimal("3700")
    assert result.base.exchange_difference == Decimal("-100")


def test_total_de_referencias_cuantiza_despues_de_sumar_conversiones(entorno_contable):
    """Dos facturas de USD 0.01 a 36.50 suman NIO 0.73, sin redondeo prematuro."""
    with entorno_contable.app.app_context():
        total, warnings = SettlementEngine().payment_reference_total(
            [
                {"reference_id": "A", "currency": "USD", "pending_amount": "0.01"},
                {"reference_id": "B", "currency": "USD", "pending_amount": "0.01"},
            ],
            "NIO",
            FECHA,
        )

    assert total == Decimal("0.73")
    assert warnings == []


def test_settlement_parcial_combina_retencion_descuento_y_efectivo():
    """La liquidación parcial cuadra efectivo, retención y descuento antes de postear."""
    resultado = SettlementEngine().calculate(
        document_total=Decimal("1000"),
        open_balance=Decimal("1000"),
        settlement_amount=Decimal("400"),
        withholding_rules=[_retencion(Decimal("10"))],
        options=SettlementOptions(
            document_currency="NIO",
            company_currency="NIO",
            actual_cash_amount=Decimal("340"),
            eligible_discount_amount=Decimal("20"),
        ),
    )

    assert resultado.errors == []
    assert resultado.withholding_amount == Decimal("40")
    assert resultado.cash_amount == Decimal("340")
    assert resultado.payment_discount_amount == Decimal("20")
    assert resultado.remaining_balance == Decimal("600")
    assert [linea.line_id for linea in resultado.settlement_lines] == ["SETTLE-001", "SETTLE-002"]
    assert [paso.concept for paso in resultado.audit_trail] == ["withholding_tax", "payment_discount"]


def test_settlement_rechaza_retencion_mayor_que_la_liquidacion():
    """Una retención que consume toda la liquidación se rechaza sin saldo libre."""
    resultado = SettlementEngine().calculate(
        document_total=Decimal("1000"),
        open_balance=Decimal("1000"),
        settlement_amount=Decimal("400"),
        withholding_rules=[_retencion(Decimal("150"))],
        options=SettlementOptions(document_currency="NIO", company_currency="NIO"),
    )

    assert any("no pueden ser mayores" in error for error in resultado.errors)
    assert resultado.cash_amount == Decimal("0")


@pytest.mark.parametrize(
    ("direccion", "esperado_realizada", "esperado_no_realizada"),
    [
        ("sales", Decimal("40"), Decimal("60")),
        ("purchase", Decimal("-40"), Decimal("-60")),
    ],
)
def test_settlement_moneda_extranjera_calculo_diferencia_realizada_y_pendiente(
    direccion, esperado_realizada, esperado_no_realizada
):
    """La tasa de liquidación valora lo cobrado y el saldo aún impago por separado."""
    resultado = SettlementEngine().calculate(
        document_total=Decimal("1000"),
        open_balance=Decimal("1000"),
        settlement_amount=Decimal("400"),
        withholding_rules=[],
        options=SettlementOptions(
            transaction_direction=direccion,
            document_currency="USD",
            company_currency="NIO",
            document_exchange_rate=Decimal("1.00"),
            settlement_exchange_rate=Decimal("1.10"),
        ),
    )

    assert resultado.errors == []
    assert resultado.exchange_difference == esperado_realizada
    assert resultado.unrealized_exchange_difference == esperado_no_realizada
    assert resultado.remaining_balance == Decimal("600")


@pytest.mark.parametrize("direccion", ["sales", "purchase"])
def test_settlement_pago_en_moneda_distinta_no_inventa_diferencia(direccion):
    """NIO 3,600 aplicados con USD 100 a tasa 36 no generan diferencia cambiaria."""
    resultado = SettlementEngine().calculate(
        document_total=Decimal("3600"),
        open_balance=Decimal("100"),
        settlement_amount=Decimal("3600"),
        withholding_rules=[],
        options=SettlementOptions(
            transaction_direction=direccion,
            document_currency="NIO",
            settlement_currency="USD",
            company_currency="NIO",
            document_exchange_rate=Decimal("1"),
            settlement_exchange_rate=Decimal("36"),
            actual_cash_amount=Decimal("100"),
        ),
    )

    assert resultado.errors == []
    assert resultado.cash_amount == Decimal("100")
    assert resultado.exchange_difference == Decimal("0")
    assert resultado.remaining_balance == Decimal("0")


@pytest.mark.parametrize(
    ("cash_amount", "expected_difference"),
    [(Decimal("3700"), Decimal("-100")), (Decimal("3500"), Decimal("100"))],
)
def test_settlement_pago_usd_desde_moneda_funcional_reconoce_diferencia_realizada(
    cash_amount: Decimal, expected_difference: Decimal
):
    """El pago NIO liquida el valor USD histórico y reconoce pérdida o ganancia realizada."""
    result = SettlementEngine().calculate(
        document_total=Decimal("100"),
        open_balance=Decimal("3600"),
        settlement_amount=Decimal("100"),
        withholding_rules=[],
        options=SettlementOptions(
            transaction_direction="purchase",
            document_currency="USD",
            settlement_currency="NIO",
            company_currency="NIO",
            document_exchange_rate=Decimal("36"),
            settlement_exchange_rate=Decimal("1"),
            actual_cash_amount=cash_amount,
        ),
    )

    assert result.errors == []
    assert result.cash_amount == cash_amount
    assert result.exchange_difference == expected_difference
    assert result.remaining_balance == Decimal("0")


def test_settlement_pago_entre_monedas_sin_tasa_no_se_calcula():
    """Una liquidación entre monedas se rechaza si no tiene tasa de pago vigente."""
    result = SettlementEngine().calculate(
        document_total=Decimal("100"),
        open_balance=Decimal("100"),
        settlement_amount=Decimal("100"),
        withholding_rules=[],
        options=SettlementOptions(
            transaction_direction="purchase",
            document_currency="USD",
            settlement_currency="NIO",
            company_currency="USD",
            actual_cash_amount=Decimal("3700"),
        ),
    )

    assert any("No existe una tasa de cambio vigente" in error for error in result.errors)


def _fingerprint_derivado(snapshot: dict) -> str:
    """Recalcula independientemente la huella JSON canónica sin la propia huella."""

    def serializar_valor(value):
        if isinstance(value, Decimal):
            return str(value)
        if isinstance(value, (date, datetime)):
            return value.isoformat()
        raise TypeError(f"Tipo no soportado en el snapshot de prueba: {type(value).__name__}")

    canonico = json.loads(json.dumps(snapshot, default=serializar_valor, sort_keys=True))
    canonico["metadata"].pop("fingerprint")
    return sha256(json.dumps(canonico, default=serializar_valor, sort_keys=True).encode()).hexdigest()


def test_snapshot_registra_version_resultados_y_huella_del_contenido(monkeypatch):
    """La huella se deriva del contenido canónico, incluidos los importes del motor."""
    fecha_fija = datetime(2026, 5, 15, 12, 0, 0)
    monkeypatch.setattr(serializer_module, "datetime", SimpleNamespace(now=lambda: fecha_fija))
    serializador = SnapshotSerializer()
    contexto = _contexto()

    base = serializador.serialize(
        contexto,
        {"fiscal": FiscalResult(net_goods_total=Decimal("100"), document_tax_total=Decimal("15"))},
    )
    otro = serializador.serialize(
        contexto,
        {"fiscal": FiscalResult(net_goods_total=Decimal("100"), document_tax_total=Decimal("20"))},
    )

    assert base["metadata"]["version"] == "1.1"
    assert base["metadata"]["engine_version"] == "2.0.0"
    assert base["metadata"]["event_type"] == "confirmed"
    assert base["metadata"]["document_type"] == "sales_invoice"
    assert base["results"]["fiscal"]["document_tax_total"] == Decimal("15")
    assert base["metadata"]["fingerprint"] == _fingerprint_derivado(base)
    assert otro["metadata"]["fingerprint"] == _fingerprint_derivado(otro)
    assert base["metadata"]["fingerprint"] != otro["metadata"]["fingerprint"]


def test_snapshotcodifica_decimales_fechas_y_datos_y_hace_roundtrip():
    """El JSON del snapshot conserva fechas ISO e importes como texto exacto."""
    serializador = SnapshotSerializer()
    snapshot = serializador.serialize(
        _contexto(moneda="USD", company_currency="NIO"),
        {"settlement": SettlementResult(cash_amount=Decimal("99.99"))},
    )

    datos = json.loads(serializador.to_json(snapshot))

    assert datos["context"]["transaction_date"] == "2026-05-15"
    assert datos["context"]["currency"] == "USD"
    assert datos["results"]["settlement"]["cash_amount"] == "99.99"
    assert datos["metadata"]["fingerprint"] == snapshot["metadata"]["fingerprint"]


def _crear_factura() -> tuple[str, str, str]:
    """Crea una venta real con compañía, período, moneda y tercero del fixture."""
    cliente = database.session.execute(select(Party).filter_by(code="CLI001")).scalar_one()
    administrador = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
    factura = SalesInvoice(
        company="cacao",
        posting_date=FECHA,
        document_date=FECHA,
        document_no=f"PV-ENG-{uuid4().hex[:8]}",
        customer_id=cliente.id,
        customer_name=cliente.name,
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
        total=Decimal("100"),
        grand_total=Decimal("100"),
        outstanding_amount=Decimal("100"),
    )
    database.session.add(factura)
    database.session.flush()
    return str(factura.id), str(cliente.id), str(administrador.id)


def test_post_proforma_to_gl_registra_lineas_correctas_en_todos_los_libros(entorno_contable_aislado):
    """La proforma conserva cuenta y naturaleza del movimiento en cada libro activo."""
    env = entorno_contable_aislado
    with env.app.app_context():
        factura_id, cliente_id, administrador_id = _crear_factura()
        cxc = database.session.execute(
            select(Accounts).where(Accounts.entity == "cacao", Accounts.code == "1105")
        ).scalar_one()
        ventas = database.session.execute(
            select(Accounts).where(Accounts.entity == "cacao", Accounts.code == "4101")
        ).scalar_one()
        libros = (
            database.session.execute(select(Book.id).where(Book.entity == "cacao", Book.status == "activo")).scalars().all()
        )
        contexto = CalculationContext(
            company_id="cacao",
            document_type="sales_invoice",
            event_type="confirmed",
            transaction_direction="sales",
            transaction_date=FECHA,
            posting_date=FECHA,
            party_type="customer",
            party_id=cliente_id,
            currency="NIO",
            company_currency="NIO",
            references=AccountingReferences(party_account=cxc.id, income_account=ventas.id),
        )
        proforma = JournalEntryProforma(
            lines=[
                JournalEntryLineProforma(
                    account_id=cxc.id,
                    debit=Decimal("100"),
                    amount_company_currency=Decimal("100"),
                    amount_transaction_currency=Decimal("100"),
                    transaction_currency="NIO",
                    company_currency="NIO",
                    party_id=cliente_id,
                ),
                JournalEntryLineProforma(
                    account_id=ventas.id,
                    credit=Decimal("100"),
                    amount_company_currency=Decimal("100"),
                    amount_transaction_currency=Decimal("100"),
                    transaction_currency="NIO",
                    company_currency="NIO",
                    party_id=cliente_id,
                ),
            ],
            memo="Venta de prueba del motor",
        )
        factura = database.session.get(SalesInvoice, factura_id)
        with audit_actor(administrador_id, "Suite accounting_engine"):
            entradas = post_proforma_to_gl(document=factura, context=contexto, proforma=proforma)
            database.session.commit()

        assert len(entradas) == 2 * len(libros)
        filas = (
            database.session.execute(
                select(GLEntry).where(GLEntry.voucher_type == "sales_invoice", GLEntry.voucher_id == factura_id)
            )
            .scalars()
            .all()
        )
        assert len(filas) == 2 * len(libros)
        assert {fila.ledger_id for fila in filas} == set(libros)
        for ledger_id in {fila.ledger_id for fila in filas}:
            libro = [fila for fila in filas if fila.ledger_id == ledger_id]
            lineas_reales = sorted((fila.account_id, Decimal(fila.debit), Decimal(fila.credit)) for fila in libro)
            assert lineas_reales == sorted(
                [
                    (cxc.id, Decimal("100"), Decimal("0")),
                    (ventas.id, Decimal("0"), Decimal("100")),
                ]
            )
        assert all(fila.is_cancelled is False for fila in filas)


def test_post_proforma_to_gl_rechaza_asiento_descuadrado_sin_escribir_gl(entorno_contable_aislado):
    """Una proforma descuadrada se rechaza antes de crear cualquier evidencia."""
    env = entorno_contable_aislado
    with env.app.app_context():
        factura_id, cliente_id, administrador_id = _crear_factura()
        cxc = database.session.execute(
            select(Accounts).where(Accounts.entity == "cacao", Accounts.code == "1105")
        ).scalar_one()
        ventas = database.session.execute(
            select(Accounts).where(Accounts.entity == "cacao", Accounts.code == "4101")
        ).scalar_one()
        contexto = CalculationContext(
            company_id="cacao",
            document_type="sales_invoice",
            event_type="confirmed",
            transaction_direction="sales",
            transaction_date=FECHA,
            posting_date=FECHA,
            party_type="customer",
            party_id=cliente_id,
            currency="NIO",
            company_currency="NIO",
            references=AccountingReferences(party_account=cxc.id, income_account=ventas.id),
        )
        proforma = JournalEntryProforma(
            lines=[
                JournalEntryLineProforma(account_id=cxc.id, debit=Decimal("100")),
                JournalEntryLineProforma(account_id=ventas.id, credit=Decimal("99")),
            ]
        )
        factura = database.session.get(SalesInvoice, factura_id)
        with audit_actor(administrador_id, "Suite accounting_engine"):
            with pytest.raises(PostingError, match="no balancea"):
                post_proforma_to_gl(document=factura, context=contexto, proforma=proforma)
            database.session.rollback()

        entradas = (
            database.session.execute(
                select(GLEntry).where(GLEntry.voucher_type == "sales_invoice", GLEntry.voucher_id == factura_id)
            )
            .scalars()
            .all()
        )
        assert entradas == []


@pytest.mark.parametrize(
    "resultado_error",
    [
        FiscalResult(errors=["Error fiscal inyectado"]),
        SettlementResult(errors=["Error de liquidación inyectado"]),
    ],
    ids=["fiscal", "settlement"],
)
def test_post_proforma_to_gl_aborta_si_recalculo_secundario_reporta_error(
    entorno_contable_aislado, monkeypatch, resultado_error
):
    """Un error del motor en el libro alterno aborta el posteo completo sin GL."""
    from cacao_accounting.accounting_engine.orchestrator import event_orchestrator

    env = entorno_contable_aislado
    with env.app.app_context():
        factura_id, cliente_id, administrador_id = _crear_factura()
        cxc = database.session.execute(
            select(Accounts).where(Accounts.entity == "cacao", Accounts.code == "1105")
        ).scalar_one()
        ventas = database.session.execute(
            select(Accounts).where(Accounts.entity == "cacao", Accounts.code == "4101")
        ).scalar_one()
        libro_alterno = database.session.execute(select(Book).where(Book.entity == "cacao", Book.code == "NIIF")).scalar_one()
        libro_alterno.currency = "USD"
        database.session.commit()
        contexto = CalculationContext(
            company_id="cacao",
            document_type="sales_invoice",
            event_type="confirmed",
            transaction_direction="sales",
            transaction_date=FECHA,
            posting_date=FECHA,
            party_type="customer",
            party_id=cliente_id,
            currency="NIO",
            company_currency="NIO",
            references=AccountingReferences(party_account=cxc.id, income_account=ventas.id),
        )
        proforma = JournalEntryProforma(
            lines=[
                JournalEntryLineProforma(
                    account_id=cxc.id,
                    debit=Decimal("100"),
                    amount_company_currency=Decimal("100"),
                    amount_transaction_currency=Decimal("100"),
                    transaction_currency="NIO",
                    company_currency="NIO",
                    party_id=cliente_id,
                ),
                JournalEntryLineProforma(
                    account_id=ventas.id,
                    credit=Decimal("100"),
                    amount_company_currency=Decimal("100"),
                    amount_transaction_currency=Decimal("100"),
                    transaction_currency="NIO",
                    company_currency="NIO",
                    party_id=cliente_id,
                ),
            ]
        )

        def handle_event_con_error(self, context):
            """Inyecta el contrato defensivo que el recálculo por libro debe respetar."""
            return {"engine": resultado_error, "proforma": proforma}

        monkeypatch.setattr(event_orchestrator.BusinessEventOrchestrator, "handle_event", handle_event_con_error)
        factura = database.session.get(SalesInvoice, factura_id)
        with audit_actor(administrador_id, "Suite accounting_engine"):
            with pytest.raises(PostingError, match="inyectado"):
                post_proforma_to_gl(document=factura, context=contexto, proforma=proforma)
            database.session.rollback()

        entradas = (
            database.session.execute(
                select(GLEntry).where(GLEntry.voucher_type == "sales_invoice", GLEntry.voucher_id == factura_id)
            )
            .scalars()
            .all()
        )
        assert entradas == []
