# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Servicio público de cobro de facturas sobre cuentas Banco/Efectivo."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from cacao_accounting.approval_engine import approved_execution
from cacao_accounting.bancos.collection_service import (
    CollectionAuthorizationError,
    CollectionConflictError,
    CollectionRequest,
    create_customer_collection,
)
from cacao_accounting.contabilidad.arap_gl_reconciliation import reconcile_arap_to_gl
from cacao_accounting.contabilidad.posting_service import PostingError, cancel_document, submit_document
from cacao_accounting.database import (
    ARAPLedgerEntry,
    Accounts,
    AuditTrail,
    BankAccount,
    CacaoConfig,
    DocumentRelation,
    Entity,
    ExchangeRate,
    GLEntry,
    Item,
    Modules,
    Party,
    PaymentEntry,
    PaymentReference,
    Roles,
    RolesAccess,
    RolesUser,
    SalesInvoice,
    SalesInvoiceItem,
    User,
    UserCompanyAccess,
    database,
)
from cacao_accounting.document_flow.payment import compute_outstanding_amount
from cacao_accounting.internal_control_service import audit_actor

pytestmark = pytest.mark.database
FECHA = date(2026, 5, 15)


def _admin(company: str = "cacao") -> User:
    """Devuelve el administrador activo con acceso explícito a la compañía."""
    admin = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
    if (
        database.session.execute(select(UserCompanyAccess.id).filter_by(user_id=admin.id, company_code=company)).first()
        is None
    ):
        database.session.add(UserCompanyAccess(user_id=admin.id, company_code=company))
        database.session.commit()
    return admin


def _cash_account(company: str = "cacao", *, currency: str = "NIO") -> BankAccount:
    """Crea una cuenta de efectivo BankAccount activa con su cuenta GL."""
    suffix = uuid4().hex[:8]
    gl_account = database.session.execute(select(Accounts).filter_by(entity=company, code="1101")).scalar_one_or_none()
    if currency != "NIO" or gl_account is None:
        gl_account = Accounts(
            entity=company,
            code=f"1101-{suffix}",
            name=f"Caja {suffix}",
            classification="asset",
            account_type="cash",
            currency=currency,
            active=True,
            enabled=True,
            group=False,
        )
        database.session.add(gl_account)
        database.session.flush()
    bank_account = BankAccount(
        company=company,
        account_kind="cash",
        account_name=f"Caja POS {suffix}",
        account_no=f"CASH-{suffix}",
        currency=currency,
        gl_account_id=gl_account.id,
        is_active=True,
    )
    database.session.add(bank_account)
    database.session.commit()
    return bank_account


def _bank_account(company: str = "cacao") -> BankAccount:
    """Crea una cuenta bancaria activa con su cuenta GL de tipo banco."""
    suffix = uuid4().hex[:8]
    gl_account = database.session.execute(select(Accounts).filter_by(entity=company, code="1102")).scalar_one_or_none()
    if gl_account is None:
        gl_account = Accounts(
            entity=company,
            code=f"1102-{suffix}",
            name=f"Banco {suffix}",
            classification="asset",
            account_type="bank",
            currency="NIO",
            active=True,
            enabled=True,
            group=False,
        )
        database.session.add(gl_account)
        database.session.flush()
    bank_account = BankAccount(
        company=company,
        account_kind="bank",
        account_name=f"Cuenta POS {suffix}",
        account_no=f"BANK-{suffix}",
        currency="NIO",
        gl_account_id=gl_account.id,
        is_active=True,
    )
    database.session.add(bank_account)
    database.session.commit()
    return bank_account


def _bridge_account(company: str = "cacao") -> Accounts:
    """Crea una cuenta puente de tarjetas activa y hoja."""
    suffix = uuid4().hex[:8]
    account = Accounts(
        entity=company,
        code=f"TARJ-{suffix}",
        name=f"Tarjetas por liquidar {suffix}",
        classification="asset",
        account_type="asset",
        currency="NIO",
        active=True,
        enabled=True,
        group=False,
    )
    database.session.add(account)
    database.session.commit()
    return account


def _posted_invoice(
    *,
    currency: str = "NIO",
    total: str = "100",
    exchange_rate: str = "1",
    rate: str | None = None,
    is_pos: bool = False,
    customer_code: str = "CLI001",
) -> SalesInvoice:
    """Crea y contabiliza una factura de venta para el cobro de prueba."""
    admin = _admin()
    customer = database.session.execute(select(Party).filter_by(code=customer_code)).scalar_one()
    item = database.session.execute(select(Item).filter_by(code="ART01")).scalar_one()
    income = database.session.execute(select(Accounts).filter_by(entity="cacao", code="4101")).scalar_one()
    amount = Decimal(total)
    invoice_rate = Decimal(exchange_rate)
    invoice = SalesInvoice(
        company="cacao",
        posting_date=FECHA,
        document_date=FECHA,
        document_no=f"V-{uuid4().hex[:10]}",
        customer_id=customer.id,
        customer_name=customer.name,
        transaction_currency=currency,
        base_currency="NIO",
        exchange_rate=invoice_rate,
        total=amount,
        base_total=amount * invoice_rate,
        grand_total=amount,
        base_grand_total=amount * invoice_rate,
        outstanding_amount=amount,
        base_outstanding_amount=amount * invoice_rate,
        is_pos=is_pos,
    )
    database.session.add(invoice)
    database.session.flush()
    unit_rate = Decimal(rate) if rate is not None else amount
    database.session.add(
        SalesInvoiceItem(
            sales_invoice_id=invoice.id,
            item_code=item.code,
            item_name=item.name,
            qty=Decimal("1"),
            qty_in_base_uom=Decimal("1"),
            uom="UND",
            rate=unit_rate,
            amount=amount,
            base_amount=amount * invoice_rate,
            income_account_id=income.id,
        )
    )
    database.session.flush()
    with audit_actor(str(admin.id), admin.name), approved_execution(invoice, str(admin.id)):
        submit_document(invoice)
    database.session.commit()
    return invoice


def _pos_cancellation_actor(*, can_cancel: bool = True) -> User:
    """Create a POS-only user whose cancellation grant is explicit."""
    module = database.session.execute(select(Modules).filter_by(module="pos")).scalar_one_or_none()
    if module is None:
        module = Modules(module="pos", default=False, enabled=True)
        database.session.add(module)
        database.session.flush()
    suffix = uuid4().hex[:8]
    role = Roles(name=f"pos-cancel-{suffix}", note="POS cancellation")
    user = User(
        user=f"pos-cancel-{suffix}",
        name="POS cancellation operator",
        password=b"unused",
        active=True,
        classification="user",
        company="cacao",
    )
    database.session.add_all([role, user])
    database.session.flush()
    database.session.add_all(
        [
            RolesAccess(rol_id=role.id, module_id=module.id, access=True, view=True, create=True, set_null=can_cancel),
            RolesUser(user_id=user.id, role_id=role.id, active=True),
            UserCompanyAccess(user_id=user.id, company_code="cacao"),
        ]
    )
    database.session.flush()
    return user


def test_collection_posts_payment_gl_ar_and_audit_atomically(entorno_contable_aislado_o_postgresql):
    """Un cobro NIO crea pago, referencia, relación, GL y AR conciliados."""
    env = entorno_contable_aislado_o_postgresql
    app = env.app
    with app.app_context():
        admin = _admin()
        account = _cash_account()
        invoice = _posted_invoice()
        payment = create_customer_collection(
            CollectionRequest(
                company="cacao",
                actor_id=str(admin.id),
                bank_account_id=str(account.id),
                currency="NIO",
                amount="60",
                invoice_id=str(invoice.id),
                reference_no="TRANSFER-1",
                posting_date=FECHA,
                mode_of_payment="cash",
                remarks="Cobro mostrador",
                idempotency_key="sale-collection-1",
            )
        )
        database.session.commit()
        payment_id = payment.id
        invoice_id = invoice.id
        account_id = account.id
        gl_account_id = account.gl_account_id
        admin_id = admin.id
    with app.app_context():
        saved = database.session.get(PaymentEntry, payment_id)
        assert saved is not None
        assert saved.docstatus == 1
        assert saved.payment_type == "receive"
        assert saved.bank_account_id == account_id
        assert saved.paid_to_account_id == gl_account_id
        assert saved.paid_from_account_id is None
        assert saved.reference_no == "TRANSFER-1"
        assert saved.remarks == "Cobro mostrador"
        assert saved.received_amount == Decimal("60")
        saved_invoice = database.session.get(SalesInvoice, invoice_id)
        assert compute_outstanding_amount(saved_invoice) == Decimal("40")
        reference = database.session.execute(
            select(PaymentReference).filter_by(payment_id=payment_id, reference_id=invoice_id)
        ).scalar_one()
        assert reference.allocated_amount == Decimal("60")
        assert reference.outstanding_amount_after == Decimal("40")
        assert database.session.execute(
            select(DocumentRelation).filter_by(
                source_type="sales_invoice",
                source_id=invoice_id,
                target_type="payment_entry",
                target_id=payment_id,
            )
        ).scalar_one().amount == Decimal("60")
        payment_gl = (
            database.session.execute(
                select(GLEntry).where(GLEntry.voucher_type == "payment_entry", GLEntry.voucher_id == payment_id)
            )
            .scalars()
            .all()
        )
        assert payment_gl
        assert sum(entry.debit - entry.credit for entry in payment_gl) == Decimal("0")
        arap_entries = (
            database.session.execute(
                select(ARAPLedgerEntry).where(
                    ARAPLedgerEntry.document_type == "payment_entry",
                    ARAPLedgerEntry.document_id == payment_id,
                )
            )
            .scalars()
            .all()
        )
        assert arap_entries
        reconcile_arap_to_gl(company="cacao", party_type="customer", party_id=saved.party_id, as_of_date=FECHA)
        actions = (
            database.session.execute(
                select(AuditTrail.action)
                .filter_by(document_type="payment_entry", document_id=payment_id)
                .order_by(AuditTrail.timestamp)
            )
            .scalars()
            .all()
        )
        assert actions == ["created", "submitted"]
        assert all(
            event.actor_user_id == admin_id
            for event in database.session.execute(
                select(AuditTrail).filter_by(document_type="payment_entry", document_id=payment_id)
            ).scalars()
        )


def test_collection_foreign_currency_converts_base_and_reconciles(entorno_contable_aislado_o_postgresql):
    """Un cobro en moneda distinta conserva tasas, importes base y conciliación."""
    env = entorno_contable_aislado_o_postgresql
    app = env.app
    with app.app_context():
        admin = _admin()
        database.session.add(ExchangeRate(origin="USD", destination="NIO", date=FECHA, rate=Decimal("36.50")))
        database.session.commit()
        account = _cash_account(currency="USD")
        invoice = _posted_invoice(currency="USD", total="10", exchange_rate="36.50", rate="10")
        payment = create_customer_collection(
            CollectionRequest(
                company="cacao",
                actor_id=str(admin.id),
                bank_account_id=str(account.id),
                currency="USD",
                amount="5",
                invoice_id=str(invoice.id),
                posting_date=FECHA,
                mode_of_payment="cash",
                reference_no="USD-REF",
            )
        )
        database.session.commit()
        payment_id = payment.id
        invoice_id = invoice.id
    with app.app_context():
        saved = database.session.get(PaymentEntry, payment_id)
        assert saved is not None
        assert saved.currency == "USD"
        assert saved.base_currency == "NIO"
        assert saved.received_amount == Decimal("5")
        assert saved.base_received_amount == Decimal("182.50")
        saved_invoice = database.session.get(SalesInvoice, invoice_id)
        assert compute_outstanding_amount(saved_invoice) == Decimal("5")
        reference = database.session.execute(
            select(PaymentReference).filter_by(payment_id=payment_id, reference_id=invoice_id)
        ).scalar_one()
        assert reference.payment_currency == "USD"
        assert reference.payment_amount == Decimal("5")
        assert reference.base_allocated_amount == Decimal("182.50")
        reconcile_arap_to_gl(
            company="cacao",
            party_type="customer",
            party_id=saved.party_id,
            as_of_date=FECHA,
        )


def test_collection_requires_explicit_pos_authorization_without_cash_roles(entorno_contable_aislado_o_postgresql):
    """Un cajero POS cobra con permiso POS explícito sin roles de Bancos."""
    env = entorno_contable_aislado_o_postgresql
    app = env.app
    with app.app_context():
        _admin()
        database.session.add(Modules(module="pos", default=False, enabled=True))
        database.session.flush()
        pos_module = database.session.execute(select(Modules).filter_by(module="pos")).scalar_one()
        role = Roles(name=f"pos-user-{uuid4().hex[:6]}", note="POS")
        user = User(
            user=f"seller-{uuid4().hex[:6]}",
            name="Cajero POS",
            password=b"unused",
            active=True,
            classification="user",
            company="cacao",
        )
        database.session.add_all([role, user])
        database.session.flush()
        database.session.add_all(
            [
                RolesAccess(rol_id=role.id, module_id=pos_module.id, access=True, view=True, create=True),
                RolesUser(user_id=user.id, role_id=role.id, active=True),
                UserCompanyAccess(user_id=user.id, company_code="cacao"),
            ]
        )
        database.session.commit()
        account = _cash_account()
        invoice = _posted_invoice(total="20")
        with pytest.raises(CollectionAuthorizationError):
            create_customer_collection(
                CollectionRequest(
                    company="cacao",
                    actor_id=str(user.id),
                    bank_account_id=str(account.id),
                    currency="NIO",
                    amount="20",
                    invoice_id=str(invoice.id),
                    posting_date=FECHA,
                )
            )
        payment = create_customer_collection(
            CollectionRequest(
                company="cacao",
                actor_id=str(user.id),
                bank_account_id=str(account.id),
                currency="NIO",
                amount="20",
                invoice_id=str(invoice.id),
                posting_date=FECHA,
                authorization="pos",
            )
        )
        database.session.commit()
        assert payment.docstatus == 1
        assert payment.received_amount == Decimal("20")
        document = database.session.get(PaymentEntry, payment.id)
        assert document is not None and document.docstatus == 1
        event = database.session.execute(
            select(AuditTrail).filter_by(document_type="payment_entry", document_id=payment.id, action="created")
        ).scalar_one()
        assert event.actor_user_id == user.id


def test_pos_authorization_cancels_pos_documents_when_approval_engine_is_enabled(entorno_contable_aislado_o_postgresql):
    """Explicit POS authority cancels its posted sale through the same execution scope as posting."""
    env = entorno_contable_aislado_o_postgresql
    with env.app.app_context():
        _admin()
        actor = _pos_cancellation_actor()
        account = _cash_account()
        invoice = _posted_invoice(is_pos=True)
        payment = create_customer_collection(
            CollectionRequest(
                company="cacao",
                actor_id=str(actor.id),
                bank_account_id=str(account.id),
                currency="NIO",
                amount="20",
                invoice_id=str(invoice.id),
                posting_date=FECHA,
                authorization="pos",
                idempotency_key=f"pos-sale:{uuid4().hex}:payment:0",
            )
        )
        config = database.session.execute(
            select(CacaoConfig).filter_by(key="approval_engine_enabled_cacao")
        ).scalar_one_or_none()
        if config is None:
            database.session.add(CacaoConfig(key="approval_engine_enabled_cacao", value="true"))
        else:
            config.value = "true"
        database.session.flush()

        with audit_actor(str(actor.id), actor.name):
            cancel_document(
                payment,
                reason="Anulación POS de prueba",
                actor_user_id=str(actor.id),
                authorization="pos",
            )
            from cacao_accounting.document_flow.service import (
                refresh_source_caches_for_target,
                revert_relations_for_target,
            )

            revert_relations_for_target("payment_entry", str(payment.id))
            refresh_source_caches_for_target("payment_entry", str(payment.id))
            cancel_document(
                invoice,
                reason="Anulación POS de prueba",
                actor_user_id=str(actor.id),
                authorization="pos",
            )
        database.session.commit()

        assert database.session.get(PaymentEntry, payment.id).docstatus == 2
        assert database.session.get(SalesInvoice, invoice.id).docstatus == 2


def test_pos_cancellation_requires_pos_cancel_permission_and_pos_document(entorno_contable_aislado_o_postgresql):
    """The POS cancellation channel rejects missing permission and non-POS invoices."""
    env = entorno_contable_aislado_o_postgresql
    with env.app.app_context():
        _admin()
        actor_without_cancel = _pos_cancellation_actor(can_cancel=False)
        invoice = _posted_invoice(is_pos=True)
        with pytest.raises(PermissionError):
            cancel_document(
                invoice,
                reason="No autorizado",
                actor_user_id=str(actor_without_cancel.id),
                authorization="pos",
            )
        assert database.session.get(SalesInvoice, invoice.id).docstatus == 1

        actor = _pos_cancellation_actor()
        ordinary_invoice = _posted_invoice()
        with pytest.raises(PostingError):
            cancel_document(
                ordinary_invoice,
                reason="No es venta POS",
                actor_user_id=str(actor.id),
                authorization="pos",
            )
        assert database.session.get(SalesInvoice, ordinary_invoice.id).docstatus == 1


def test_collection_rollback_removes_invoice_payment_gl_and_ar(entorno_contable_aislado_o_postgresql):
    """El servicio no confirma: un rollback revierte factura y cobro juntos."""
    env = entorno_contable_aislado_o_postgresql
    app = env.app
    with app.app_context():
        admin = _admin()
        account = _cash_account()
        before = {
            "payments": database.session.execute(select(func.count(PaymentEntry.id))).scalar_one(),
            "invoices": database.session.execute(select(func.count(SalesInvoice.id))).scalar_one(),
            "gl": database.session.execute(select(func.count(GLEntry.id))).scalar_one(),
            "arap": database.session.execute(select(func.count(ARAPLedgerEntry.id))).scalar_one(),
        }
        customer = database.session.execute(select(Party).filter_by(code="CLI001")).scalar_one()
        item = database.session.execute(select(Item).filter_by(code="ART01")).scalar_one()
        income = database.session.execute(select(Accounts).filter_by(entity="cacao", code="4101")).scalar_one()
        invoice = SalesInvoice(
            company="cacao",
            posting_date=FECHA,
            document_date=FECHA,
            document_no=f"ROLLBACK-{uuid4().hex[:8]}",
            customer_id=customer.id,
            customer_name=customer.name,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            total=Decimal("30"),
            base_total=Decimal("30"),
            grand_total=Decimal("30"),
            base_grand_total=Decimal("30"),
            outstanding_amount=Decimal("30"),
            base_outstanding_amount=Decimal("30"),
        )
        database.session.add(invoice)
        database.session.flush()
        database.session.add(
            SalesInvoiceItem(
                sales_invoice_id=invoice.id,
                item_code=item.code,
                item_name=item.name,
                qty=Decimal("1"),
                qty_in_base_uom=Decimal("1"),
                uom="UND",
                rate=Decimal("30"),
                amount=Decimal("30"),
                base_amount=Decimal("30"),
                income_account_id=income.id,
            )
        )
        database.session.flush()
        with audit_actor(str(admin.id), admin.name), approved_execution(invoice, str(admin.id)):
            submit_document(invoice)
        payment = create_customer_collection(
            CollectionRequest(
                company="cacao",
                actor_id=str(admin.id),
                bank_account_id=str(account.id),
                currency="NIO",
                amount="30",
                invoice_id=str(invoice.id),
                posting_date=FECHA,
                idempotency_key="rollback-key",
            )
        )
        assert payment.docstatus == 1
        database.session.rollback()
        assert database.session.execute(select(func.count(PaymentEntry.id))).scalar_one() == before["payments"]
        assert database.session.execute(select(func.count(SalesInvoice.id))).scalar_one() == before["invoices"]
        assert database.session.execute(select(func.count(GLEntry.id))).scalar_one() == before["gl"]
        assert database.session.execute(select(func.count(ARAPLedgerEntry.id))).scalar_one() == before["arap"]


def test_collection_idempotency_reuses_payment_and_rejects_changed_payload(entorno_contable_aislado_o_postgresql):
    """La clave idempotente no duplica el pago y rechaza un payload distinto."""
    env = entorno_contable_aislado_o_postgresql
    app = env.app
    with app.app_context():
        admin = _admin()
        account = _cash_account()
        invoice = _posted_invoice(total="40")
        kwargs = {
            "company": "cacao",
            "actor_id": str(admin.id),
            "bank_account_id": str(account.id),
            "currency": "NIO",
            "amount": "20",
            "invoice_id": str(invoice.id),
            "posting_date": FECHA,
            "idempotency_key": "collection-idem-1",
        }
        first = create_customer_collection(CollectionRequest(**kwargs))
        database.session.commit()
        second = create_customer_collection(CollectionRequest(**kwargs))
        assert second.id == first.id
        with pytest.raises(CollectionConflictError):
            create_customer_collection(CollectionRequest(**{**kwargs, "amount": "10"}))
        database.session.rollback()
        assert (
            database.session.execute(select(func.count(PaymentEntry.id)).filter_by(payment_type="receive")).scalar_one() == 1
        )


def test_collection_validates_active_authorized_account_and_invoice(entorno_contable_aislado_o_postgresql):
    """Rechaza cuenta inactiva, ajena, moneda incompatible y factura inválida."""
    env = entorno_contable_aislado_o_postgresql
    app = env.app
    with app.app_context():
        admin = _admin()
        account = _cash_account()
        invoice = _posted_invoice(total="25")
        account.is_active = False
        database.session.commit()
        with pytest.raises(ValueError, match="inactiva"):
            create_customer_collection(
                CollectionRequest(
                    company="cacao",
                    actor_id=str(admin.id),
                    bank_account_id=str(account.id),
                    currency="NIO",
                    amount="25",
                    invoice_id=str(invoice.id),
                    posting_date=FECHA,
                )
            )
        active = _cash_account()
        with pytest.raises(ValueError, match="no existe"):
            create_customer_collection(
                CollectionRequest(
                    company="cacao",
                    actor_id=str(admin.id),
                    bank_account_id="missing-account",
                    currency="NIO",
                    amount="25",
                    invoice_id=str(invoice.id),
                    posting_date=FECHA,
                )
            )
        with pytest.raises(ValueError, match="moneda"):
            create_customer_collection(
                CollectionRequest(
                    company="cacao",
                    actor_id=str(admin.id),
                    bank_account_id=str(active.id),
                    currency="USD",
                    amount="25",
                    invoice_id=str(invoice.id),
                    posting_date=FECHA,
                )
            )
        with pytest.raises(ValueError, match="no existe"):
            create_customer_collection(
                CollectionRequest(
                    company="cacao",
                    actor_id=str(admin.id),
                    bank_account_id=str(active.id),
                    currency="NIO",
                    amount="25",
                    invoice_id="missing-invoice",
                    posting_date=FECHA,
                )
            )
        draft = SalesInvoice(
            company="cacao",
            posting_date=FECHA,
            document_date=FECHA,
            document_no=f"DRAFT-{uuid4().hex[:8]}",
            customer_id=invoice.customer_id,
            customer_name=invoice.customer_name,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            total=Decimal("10"),
            base_total=Decimal("10"),
            grand_total=Decimal("10"),
            base_grand_total=Decimal("10"),
            outstanding_amount=Decimal("10"),
            base_outstanding_amount=Decimal("10"),
            docstatus=0,
        )
        database.session.add(draft)
        database.session.commit()
        with pytest.raises(ValueError, match="aprobado"):
            create_customer_collection(
                CollectionRequest(
                    company="cacao",
                    actor_id=str(admin.id),
                    bank_account_id=str(active.id),
                    currency="NIO",
                    amount="10",
                    invoice_id=str(draft.id),
                    posting_date=FECHA,
                )
            )
        assert (
            database.session.execute(
                select(func.count(PaymentEntry.id)).where(PaymentEntry.payment_type == "receive")
            ).scalar_one()
            == 0
        )


def test_collection_supports_explicit_bridge_account_and_payment_code(entorno_contable_aislado_o_postgresql):
    """Un cobro POS de tarjeta conserva la cuenta Banco/Efectivo y debita el puente explícito."""
    env = entorno_contable_aislado_o_postgresql
    app = env.app
    with app.app_context():
        admin = _admin()
        account = _bank_account()
        bridge = _bridge_account()
        invoice = _posted_invoice(total="50")
        payment = create_customer_collection(
            CollectionRequest(
                company="cacao",
                actor_id=str(admin.id),
                bank_account_id=str(account.id),
                currency="NIO",
                amount="50",
                invoice_id=str(invoice.id),
                posting_date=FECHA,
                mode_of_payment_code="card_terminal",
                destination_account_id=str(bridge.id),
                reference_no="AUTH-55",
                idempotency_key="pos-card-1",
            )
        )
        database.session.commit()
        payment_id = payment.id
        account_id = account.id
        bridge_id = bridge.id
        invoice_id = invoice.id
    with app.app_context():
        saved = database.session.get(PaymentEntry, payment_id)
        assert saved is not None
        assert saved.docstatus == 1
        assert saved.bank_account_id == account_id
        assert saved.paid_to_account_id == bridge_id
        assert saved.mode_of_payment == "card_terminal"
        assert compute_outstanding_amount(database.session.get(SalesInvoice, invoice_id)) == Decimal("0")
        bridge_rows = (
            database.session.execute(
                select(GLEntry).where(
                    GLEntry.voucher_type == "payment_entry",
                    GLEntry.voucher_id == payment_id,
                    GLEntry.account_id == bridge_id,
                )
            )
            .scalars()
            .all()
        )
        assert bridge_rows
        assert all(row.debit == Decimal("50") and row.credit == Decimal("0") for row in bridge_rows)
        reconcile_arap_to_gl(company="cacao", party_type="customer", party_id=saved.party_id, as_of_date=FECHA)


def test_collection_idempotency_conflicts_with_changed_bridge_options(entorno_contable_aislado_o_postgresql):
    """La misma clave con otra cuenta puente o medio de pago es un conflicto."""
    env = entorno_contable_aislado_o_postgresql
    app = env.app
    with app.app_context():
        admin = _admin()
        account = _bank_account()
        bridge = _bridge_account()
        other_bridge = _bridge_account()
        invoice = _posted_invoice(total="40")
        kwargs = {
            "company": "cacao",
            "actor_id": str(admin.id),
            "bank_account_id": str(account.id),
            "currency": "NIO",
            "amount": "40",
            "invoice_id": str(invoice.id),
            "posting_date": FECHA,
            "destination_account_id": str(bridge.id),
            "mode_of_payment_code": "card_terminal",
            "idempotency_key": "pos-card-idem",
        }
        first = create_customer_collection(CollectionRequest(**kwargs))
        database.session.commit()
        with pytest.raises(CollectionConflictError):
            create_customer_collection(CollectionRequest(**{**kwargs, "destination_account_id": str(other_bridge.id)}))
        with pytest.raises(CollectionConflictError):
            create_customer_collection(CollectionRequest(**{**kwargs, "mode_of_payment_code": "card_other"}))
        database.session.rollback()
        assert database.session.get(PaymentEntry, first.id) is not None


def test_collection_rejects_invalid_bridge_account_without_posting(entorno_contable_aislado_o_postgresql):
    """Una cuenta puente de otra compañía se rechaza antes de contabilizar el cobro."""
    env = entorno_contable_aislado_o_postgresql
    app = env.app
    with app.app_context():
        admin = _admin()
        account = _bank_account()
        other_entity_code = f"A{uuid4().hex[:7].upper()}"
        database.session.add(
            Entity(
                code=other_entity_code,
                name="Alpha",
                company_name=f"Alpha Company {uuid4().hex[:8]}",
                tax_id=f"J-{uuid4().hex[:8]}",
                currency="NIO",
                enabled=True,
            )
        )
        database.session.flush()
        other_company_bridge = Accounts(
            entity=other_entity_code,
            code=f"TARJ-{uuid4().hex[:8]}",
            name="Tarjetas Alpha",
            classification="asset",
            account_type="asset",
            currency="NIO",
            active=True,
            enabled=True,
            group=False,
        )
        database.session.add(other_company_bridge)
        database.session.commit()
        invoice = _posted_invoice(total="25")
        with pytest.raises(ValueError, match="cuenta contable de destino"):
            create_customer_collection(
                CollectionRequest(
                    company="cacao",
                    actor_id=str(admin.id),
                    bank_account_id=str(account.id),
                    currency="NIO",
                    amount="25",
                    invoice_id=str(invoice.id),
                    posting_date=FECHA,
                    destination_account_id=str(other_company_bridge.id),
                )
            )
        database.session.rollback()
        assert (
            database.session.execute(
                select(func.count(PaymentEntry.id)).where(PaymentEntry.payment_type == "receive")
            ).scalar_one()
            == 0
        )


@pytest.mark.parametrize(
    "kind", ["receive", "internal_transfer", "credit_note", "debit_note", "pay", "cash_receive", "cash_pay"]
)
def test_betty_bank_posting(entorno_contable_aislado_o_postgresql, monkeypatch, kind):
    """Verifica contabilización real, delegación y referencias duplicadas."""
    from cacao_accounting.bancos import mcp

    with entorno_contable_aislado_o_postgresql.app.app_context():
        admin = _admin()
        cash = kind.startswith("cash_")
        kind = kind.removeprefix("cash_")
        bank = _cash_account() if cash else _bank_account()
        extra = {}
        if kind == "receive":
            invoice = _posted_invoice()
            extra = dict(party_id=invoice.customer_id, invoice_id=invoice.id)
        elif kind == "pay":
            extra = dict(party_id=database.session.execute(select(Party.id).filter_by(is_supplier=True)).scalars().first())
        elif kind == "internal_transfer":
            target = _cash_account()
            target.account_kind = "bank"
            database.session.get(Accounts, target.gl_account_id).account_type = "bank"
            extra = dict(target_bank_account_id=target.id)
        else:
            extra = dict(offset_account_id=_bridge_account().id)
        args = dict(
            actor_id=admin.id,
            company_id="cacao",
            kind=kind,
            bank_account_id=bank.id,
            posting_date=FECHA.isoformat(),
            amount="10",
            currency="NIO",
            reference_no="BETTY-1",
            mode_of_payment="cash" if cash else "transfer",
            **extra,
        )
        monkeypatch.setattr(mcp, "mcp_autoapproval_eligibility", lambda *_: False)
        with pytest.raises(PermissionError):
            mcp.post_bank_operation(**args)
        monkeypatch.setattr(mcp, "mcp_autoapproval_eligibility", lambda *_: True)
        if cash:
            with pytest.raises(ValueError):
                mcp.post_bank_operation(**dict(args, mode_of_payment="transfer"))
        payment = mcp.post_bank_operation(**args)
        assert payment.bank_account_id == bank.id
        assert payment.docstatus == 1 and payment.payment_type == kind
        with pytest.raises(ValueError, match="Referencia"):
            mcp.post_bank_operation(**args)
        database.session.rollback()


@pytest.mark.parametrize("reverse", [False, True])
def test_betty_transfer_conversion(entorno_contable_aislado, monkeypatch, reverse):
    """Exige que ambos importes coincidan con Tesorería antes del posteo."""
    from cacao_accounting.bancos import mcp

    with entorno_contable_aislado.app.app_context():
        actor = _admin()
        nio = _bank_account()
        usd = _cash_account(currency="USD")
        usd.account_kind = "bank"
        database.session.get(Accounts, usd.gl_account_id).account_type = "bank"
        database.session.add(ExchangeRate(origin="USD", destination="NIO", date=FECHA, rate=Decimal("36.50")))
        database.session.flush()
        source, target, amount, received = (usd, nio, "10", "365") if reverse else (nio, usd, "365", "10")
        monkeypatch.setattr(mcp, "mcp_autoapproval_eligibility", lambda *_: True)
        args = dict(
            actor_id=actor.id,
            company_id="cacao",
            kind="internal_transfer",
            bank_account_id=source.id,
            target_bank_account_id=target.id,
            posting_date=FECHA.isoformat(),
            amount=amount,
            currency=source.currency,
            target_currency=target.currency,
            reference_no="BETTY-FX",
        )
        with pytest.raises(ValueError):
            mcp.post_bank_operation(**args)
        with pytest.raises(ValueError):
            mcp.post_bank_operation(**args, received_amount="99")
        payment = mcp.post_bank_operation(**args, received_amount=received)
        assert payment.docstatus == 1
        assert payment.paid_amount == Decimal(amount)
        assert payment.received_amount == Decimal(received)
        database.session.rollback()


def test_betty_one_deposit_two_invoices(entorno_contable_aislado, monkeypatch):
    """Aplica un depósito sin multiplicar referencias ni movimientos bancarios."""
    from cacao_accounting.bancos import mcp

    with entorno_contable_aislado.app.app_context():
        actor = _admin()
        bank = _bank_account()
        first = _posted_invoice(total="700")
        second = _posted_invoice(total="980")
        monkeypatch.setattr(mcp, "mcp_autoapproval_eligibility", lambda *_: True)
        args = dict(
            actor_id=actor.id,
            company_id="cacao",
            kind="receive",
            bank_account_id=bank.id,
            party_id=first.customer_id,
            posting_date=FECHA.isoformat(),
            amount="1680",
            currency="NIO",
            reference_no="DEPOSITO-UNICO",
        )
        lines = [{"invoice_id": first.id, "amount": "700"}, {"invoice_id": second.id, "amount": "980"}]
        for invalid in ([lines[0], lines[0]], [lines[0], dict(lines[1], amount="979")]):
            with pytest.raises(ValueError):
                mcp.post_bank_operation(**args, allocations=invalid)
        payment = mcp.post_bank_operation(**args, allocations=lines)
        assert payment.received_amount == Decimal("1680")
        assert compute_outstanding_amount(first) == compute_outstanding_amount(second) == 0
        with pytest.raises(ValueError, match="Referencia"):
            mcp.post_bank_operation(**args, allocations=lines)
        database.session.rollback()


def test_betty_deposit_multiple_customers(entorno_contable_aislado, monkeypatch):
    """Conserva la referencia bancaria y revierte el grupo si falla la segunda aplicación."""
    from cacao_accounting.bancos import mcp
    from cacao_accounting.database import CompanyParty

    with entorno_contable_aislado.app.app_context():
        actor = _admin()
        bank = _bank_account()
        customer = Party(code="CLI-1860", name="Cliente adicional", is_customer=True)
        database.session.add(customer)
        database.session.flush()
        database.session.add(CompanyParty(company="cacao", party_id=customer.id))
        invoices = [
            _posted_invoice(total="700"),
            _posted_invoice(total="980"),
            _posted_invoice(total="180", customer_code=customer.code),
        ]
        monkeypatch.setattr(mcp, "mcp_autoapproval_eligibility", lambda *_: True)
        args = dict(
            actor_id=actor.id,
            company_id="cacao",
            kind="receive",
            bank_account_id=bank.id,
            party_id="MULTIPLE",
            posting_date=FECHA.isoformat(),
            amount="1860",
            currency="NIO",
            reference_no="REF-1860",
            allocations=[dict(invoice_id=i.id, party_id=i.customer_id, amount=str(int(i.grand_total))) for i in invoices],
        )
        original = mcp.create_payment
        calls = []

        def fail_second(*params, **options):
            if calls:
                raise ValueError("segundo")
            calls.append(True)
            return original(*params, **options)

        with monkeypatch.context() as patch:
            patch.setattr(mcp, "create_payment", fail_second)
            with pytest.raises(ValueError, match="segundo"):
                mcp.post_bank_operation(**args)
        assert database.session.query(PaymentEntry).filter_by(reference_no="REF-1860").count() == 0
        payments = mcp.post_bank_operation(**args)
        assert len(payments) == 2
        assert all(p.reference_no == "REF-1860" and p.docstatus == 1 for p in payments)
        assert sorted(p.received_amount for p in payments) == [Decimal("180"), Decimal("1680")]
        assert all(compute_outstanding_amount(invoice) == 0 for invoice in invoices)
        with pytest.raises(ValueError, match="Referencia"):
            mcp.post_bank_operation(**args)
        database.session.rollback()
