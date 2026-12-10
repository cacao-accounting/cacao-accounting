# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Edición de PaymentEntry en borrador: pagos, transferencias y notas.

El borrador es el único estado editable. La edición revalida la cabecera,
reemplaza las referencias provisionales revirtiendo sus relaciones con
``draft_edited`` y conserva el número de documento. Un pago aprobado, con
aprobación pendiente o inexistente no se puede editar.
"""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import select

from cacao_accounting.database import (
    Accounts,
    ApprovalRequest,
    Bank,
    BankAccount,
    DocumentRelation,
    Party,
    PaymentEntry,
    PaymentExternalReference,
    PaymentReference,
    SalesInvoice,
    User,
    database,
)


def _client(env):
    """Autentica al administrador del escenario aislado."""
    client = env.app.test_client()
    with env.app.app_context():
        admin_id = database.session.execute(select(User).filter_by(user="admin")).scalar_one().id
    with client.session_transaction() as session:
        session["_user_id"] = str(admin_id)
        session["_fresh"] = True
    return client


def _client_sin_permiso(env):
    """Autentica un usuario sin roles del módulo de bancos."""
    suffix = uuid4().hex[:8]
    user_id = f"sin-permiso-{suffix}"
    with env.app.app_context():
        user = User(
            id=user_id,
            user=user_id,
            name="Usuario sin permiso",
            password=b"unused",
            active=True,
            classification="user",
            company="cacao",
        )
        database.session.add(user)
        database.session.commit()
        auth_version = user.auth_version
    client = env.app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = user_id
        session["_auth_version"] = auth_version
        session["_fresh"] = True
    return client


def _crear_gl_banco(env, codigo: str) -> str:
    """Crea una cuenta GL imputable de tipo banco y devuelve su id."""
    with env.app.app_context():
        cuenta = Accounts(
            entity="cacao",
            code=codigo,
            name=f"Banco {codigo}",
            classification="asset",
            account_type="bank",
            currency="NIO",
            group=False,
            active=True,
            enabled=True,
        )
        database.session.add(cuenta)
        database.session.commit()
        return str(cuenta.id)


def _crear_cuenta_bancaria(env, gl_account_id: str, nombre: str) -> str:
    """Crea una cuenta bancaria activa en NIO y devuelve su id."""
    suffix = uuid4().hex[:8]
    with env.app.app_context():
        banco = Bank(name=f"Banco {nombre} {suffix}", is_active=True)
        database.session.add(banco)
        database.session.flush()
        cuenta = BankAccount(
            bank_id=banco.id,
            company="cacao",
            account_kind="bank",
            account_name=f"{nombre} {suffix}",
            account_no=f"{nombre[:3].upper()}-{suffix}",
            currency="NIO",
            gl_account_id=gl_account_id,
            is_active=True,
        )
        database.session.add(cuenta)
        database.session.commit()
        return str(cuenta.id)


def _crear_factura_venta(env, customer_id: str) -> str:
    """Crea una factura de venta aprobada con saldo pendiente."""
    suffix = uuid4().hex[:8]
    with env.app.app_context():
        factura = SalesInvoice(
            company="cacao",
            customer_id=customer_id,
            customer_name="Cliente de prueba",
            posting_date=date(2026, 5, 15),
            document_type="sales_invoice",
            document_no=f"FV-EDIT-{suffix}",
            docstatus=1,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            grand_total=Decimal("100"),
            outstanding_amount=Decimal("100"),
        )
        database.session.add(factura)
        database.session.commit()
        return str(factura.id)


def _crear_pago_borrador(
    env,
    *,
    payment_type: str = "receive",
    bank_account_id: str,
    amount: str = "50",
    reference: PaymentReference | None = None,
) -> str:
    """Crea un PaymentEntry en borrador con referencias opcionales."""
    suffix = uuid4().hex[:8]
    with env.app.app_context():
        cuenta = database.session.get(BankAccount, bank_account_id)
        pago = PaymentEntry(
            company="cacao",
            payment_type=payment_type,
            bank_account_id=bank_account_id,
            posting_date=date(2026, 5, 15),
            currency="NIO",
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            paid_amount=Decimal(amount) if payment_type in {"pay", "debit_note", "internal_transfer"} else Decimal("0"),
            received_amount=(
                Decimal(amount) if payment_type in {"receive", "credit_note", "internal_transfer"} else Decimal("0")
            ),
            paid_to_account_id=cuenta.gl_account_id if payment_type == "receive" else None,
            paid_from_account_id=cuenta.gl_account_id if payment_type == "pay" else None,
            mode_of_payment="transfer",
            document_no=f"PE-EDIT-{suffix}",
            docstatus=0,
            status="draft",
        )
        database.session.add(pago)
        database.session.flush()
        if reference is not None:
            reference.payment_id = pago.id
            database.session.add(reference)
            database.session.flush()
            database.session.add(
                DocumentRelation(
                    source_type="sales_invoice",
                    source_id=reference.reference_id,
                    source_item_id="",
                    target_type="payment_entry",
                    target_id=pago.id,
                    target_item_id=reference.id,
                    company="cacao",
                    qty=Decimal("1"),
                    rate=Decimal(str(reference.allocated_amount)),
                    amount=Decimal(str(reference.allocated_amount)),
                    relation_type="payment",
                    status="active",
                    revision=1,
                )
            )
        database.session.commit()
        return str(pago.id), (str(reference.id) if reference is not None else None)


def _referencia(factura_id: str, monto: str = "30") -> PaymentReference:
    """Construye una referencia provisional hacia una factura de venta."""
    return PaymentReference(
        reference_type="sales_invoice",
        flow_source_type="sales_invoice",
        reference_id=factura_id,
        reference_document_no=f"FV-EDIT-{factura_id[-8:]}",
        reference_date=date(2026, 5, 15),
        party_type="customer",
        currency="NIO",
        total_amount=Decimal("100"),
        outstanding_amount=Decimal("100"),
        outstanding_amount_after=Decimal("70"),
        allocated_amount=Decimal(monto),
        payment_currency="NIO",
        payment_amount=Decimal(monto),
        payment_exchange_rate=Decimal("1"),
        allocation_date=date(2026, 5, 15),
        discount_amount=Decimal("0"),
        gain_loss_amount=Decimal("0"),
    )


def _version(env, pago_id: str) -> str:
    """Lee la versión actual del pago para el bloqueo optimista."""
    with env.app.app_context():
        return str(database.session.get(PaymentEntry, pago_id).version)


def _entorno_pago(env):
    """Prepara banco, cuenta bancaria, cliente y factura del escenario."""
    banco_gl = _crear_gl_banco(env, f"1102-{uuid4().hex[:6].upper()}")
    cuenta_bancaria = _crear_cuenta_bancaria(env, banco_gl, "Operativa")
    with env.app.app_context():
        cliente = database.session.execute(select(Party).filter_by(code="CLI001")).scalar_one()
        cliente_id = str(cliente.id)
    factura = _crear_factura_venta(env, cliente_id)
    return cuenta_bancaria, cliente_id, factura


def _payload_pago(cuenta_bancaria: str, cliente_id: str, factura_id: str, *, monto: str, remarks: str):
    """Payload mínimo del formulario de pago."""
    return {
        "payment_type": "receive",
        "company": "cacao",
        "bank_account_id": cuenta_bancaria,
        "posting_date": "2026-05-15",
        "paid_amount": monto,
        "currency": "NIO",
        "party_type": "customer",
        "party_id": cliente_id,
        "mode_of_payment": "transfer",
        "reference_no": "REF-EDIT",
        "reference_date": "2026-05-15",
        "remarks": remarks,
        "lines": [
            {
                "reference_type": "sales_invoice",
                "flow_source_type": "sales_invoice",
                "reference_id": factura_id,
                "allocated_amount": monto,
            }
        ],
    }


def test_editar_pago_reemplaza_referencias_provisionales(entorno_contable_aislado):
    """La edición de un borrador actualiza el pago y reasigna sus referencias."""
    env = entorno_contable_aislado
    cuenta_bancaria, cliente_id, factura_id = _entorno_pago(env)
    referencia = _referencia(factura_id)
    pago_id, referencia_id = _crear_pago_borrador(env, bank_account_id=cuenta_bancaria, reference=referencia)
    client = _client(env)

    formulario = client.get(f"/cash_management/payment/{pago_id}/edit")
    assert formulario.status_code == 200
    assert "FV-EDIT-" in formulario.get_data(as_text=True)

    response = client.post(
        f"/cash_management/payment/{pago_id}/edit",
        data={
            "version": _version(env, pago_id),
            "payment_payload": json.dumps(
                _payload_pago(cuenta_bancaria, cliente_id, factura_id, monto="60", remarks="Editado")
            ),
        },
    )

    assert response.status_code == 302, response.get_data(as_text=True)
    with env.app.app_context():
        pago = database.session.get(PaymentEntry, pago_id)
        assert pago.received_amount == Decimal("60")
        assert pago.remarks == "Editado"
        referencias = database.session.execute(select(PaymentReference).filter_by(payment_id=pago_id)).scalars().all()
        assert len(referencias) == 1
        assert referencias[0].allocated_amount == Decimal("60")
        assert database.session.get(PaymentReference, referencia_id) is None
        relaciones = (
            database.session.execute(select(DocumentRelation).filter_by(target_type="payment_entry", target_id=pago_id))
            .scalars()
            .all()
        )
        assert any(relacion.status == "reverted" for relacion in relaciones)
        assert any(relacion.status == "active" for relacion in relaciones)


def test_editar_pago_rechaza_cambio_de_compania(entorno_contable_aislado):
    """La compañía del documento no se puede cambiar al editar."""
    env = entorno_contable_aislado
    cuenta_bancaria, cliente_id, factura_id = _entorno_pago(env)
    pago_id, _referencia_id = _crear_pago_borrador(env, bank_account_id=cuenta_bancaria)
    payload = _payload_pago(cuenta_bancaria, cliente_id, factura_id, monto="10", remarks="")
    payload["company"] = "alpha"

    response = _client(env).post(
        f"/cash_management/payment/{pago_id}/edit",
        data={"version": _version(env, pago_id), "payment_payload": json.dumps(payload)},
    )

    assert response.status_code == 200
    assert "no puede cambiarse" in response.get_data(as_text=True)
    with env.app.app_context():
        assert database.session.get(PaymentEntry, pago_id).company == "cacao"


def test_pago_aprobado_no_se_edita(entorno_contable_aislado):
    """Solo el borrador es editable; un pago aprobado redirige al detalle."""
    env = entorno_contable_aislado
    cuenta_bancaria, _cliente_id, _factura_id = _entorno_pago(env)
    pago_id, _referencia_id = _crear_pago_borrador(env, bank_account_id=cuenta_bancaria)
    with env.app.app_context():
        database.session.get(PaymentEntry, pago_id).docstatus = 1
        database.session.commit()

    response = _client(env).get(f"/cash_management/payment/{pago_id}/edit")

    assert response.status_code == 302
    assert response.headers["Location"].endswith(f"/cash_management/payment/{pago_id}")


def test_pago_con_aprobacion_pendiente_no_se_edita(entorno_contable_aislado):
    """Una solicitud de aprobación pendiente bloquea la edición."""
    env = entorno_contable_aislado
    cuenta_bancaria, _cliente_id, _factura_id = _entorno_pago(env)
    pago_id, _referencia_id = _crear_pago_borrador(env, bank_account_id=cuenta_bancaria)
    with env.app.app_context():
        admin = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        database.session.add(
            ApprovalRequest(
                document_type="payment_entry",
                document_id=pago_id,
                company_id="cacao",
                requested_by=admin.id,
                current_level=1,
                required_level=1,
                status="Pending Approval",
            )
        )
        database.session.commit()

    response = _client(env).get(f"/cash_management/payment/{pago_id}/edit")

    assert response.status_code == 302


def test_editar_pago_rechaza_cambio_de_referencia_externa(entorno_contable_aislado):
    """La referencia externa inicial es inmutable mientras el pago es borrador."""
    env = entorno_contable_aislado
    cuenta_bancaria, cliente_id, factura_id = _entorno_pago(env)
    pago_id, _referencia_id = _crear_pago_borrador(env, bank_account_id=cuenta_bancaria)
    payload = _payload_pago(cuenta_bancaria, cliente_id, factura_id, monto="10", remarks="")
    payload["external_reference"] = "REFERENCIA-NUEVA"

    response = _client(env).post(
        f"/cash_management/payment/{pago_id}/edit",
        data={"version": _version(env, pago_id), "payment_payload": json.dumps(payload)},
    )

    assert response.status_code == 200
    assert "referencia externa" in response.get_data(as_text=True).lower()
    with env.app.app_context():
        assert (
            database.session.execute(select(PaymentExternalReference).filter_by(payment_id=pago_id)).scalar_one_or_none()
            is None
        )


def test_editar_pago_con_version_obsoleta_no_persiste(entorno_contable_aislado):
    """Una versión obsoleta evita sobrescribir cambios concurrentes."""
    env = entorno_contable_aislado
    cuenta_bancaria, cliente_id, factura_id = _entorno_pago(env)
    pago_id, _referencia_id = _crear_pago_borrador(env, bank_account_id=cuenta_bancaria)
    with env.app.app_context():
        remarks_antes = database.session.get(PaymentEntry, pago_id).remarks
    payload = _payload_pago(cuenta_bancaria, cliente_id, factura_id, monto="10", remarks="No debe guardarse")

    response = _client(env).post(
        f"/cash_management/payment/{pago_id}/edit",
        data={"version": "999", "payment_payload": json.dumps(payload)},
    )

    assert response.status_code == 302
    with env.app.app_context():
        assert database.session.get(PaymentEntry, pago_id).remarks == remarks_antes


def test_pago_inexistente_responde_404(entorno_contable_aislado):
    """Editar un pago inexistente responde 404."""
    assert _client(entorno_contable_aislado).get("/cash_management/payment/no-existe/edit").status_code == 404


def test_editar_pago_requiere_permiso(entorno_contable_aislado):
    """Sin permiso de edición del módulo la ruta responde 403."""
    env = entorno_contable_aislado
    cuenta_bancaria, _cliente_id, _factura_id = _entorno_pago(env)
    pago_id, _referencia_id = _crear_pago_borrador(env, bank_account_id=cuenta_bancaria)

    assert _client_sin_permiso(env).get(f"/cash_management/payment/{pago_id}/edit").status_code == 403


def test_editar_transferencia_bancaria(entorno_contable_aislado):
    """La transferencia en borrador se edita desde su propio formulario."""
    env = entorno_contable_aislado
    gl_origen = _crear_gl_banco(env, f"1102-A{uuid4().hex[:5].upper()}")
    gl_destino = _crear_gl_banco(env, f"1102-B{uuid4().hex[:5].upper()}")
    cuenta_origen = _crear_cuenta_bancaria(env, gl_origen, "Origen")
    cuenta_destino = _crear_cuenta_bancaria(env, gl_destino, "Destino")
    with env.app.app_context():
        pago = PaymentEntry(
            company="cacao",
            payment_type="internal_transfer",
            bank_account_id=cuenta_origen,
            target_bank_account_id=cuenta_destino,
            posting_date=date(2026, 5, 15),
            currency="NIO",
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            paid_amount=Decimal("10"),
            received_amount=Decimal("10"),
            paid_from_account_id=gl_origen,
            paid_to_account_id=gl_destino,
            mode_of_payment="transfer",
            document_no=f"TR-EDIT-{uuid4().hex[:8]}",
            docstatus=0,
        )
        database.session.add(pago)
        database.session.commit()
        pago_id = str(pago.id)

    client = _client(env)
    formulario = client.get(f"/cash_management/payment/{pago_id}/edit")
    assert formulario.status_code == 200
    assert "Monto a Transferir" in formulario.get_data(as_text=True)

    response = client.post(
        f"/cash_management/payment/{pago_id}/edit",
        data={
            "version": _version(env, pago_id),
            "payment_payload": json.dumps(
                {
                    "payment_type": "internal_transfer",
                    "company": "cacao",
                    "bank_account_id": cuenta_origen,
                    "target_bank_account_id": cuenta_destino,
                    "posting_date": "2026-05-15",
                    "paid_amount": "20",
                    "currency": "NIO",
                    "target_currency": "NIO",
                    "remarks": "Transferencia editada",
                }
            ),
        },
    )

    assert response.status_code == 302, response.get_data(as_text=True)
    with env.app.app_context():
        pago = database.session.get(PaymentEntry, pago_id)
        assert pago.paid_amount == Decimal("20")
        assert pago.received_amount == Decimal("20")
        assert pago.remarks == "Transferencia editada"


def test_editar_nota_de_debito_bancaria(entorno_contable_aislado):
    """La nota de débito en borrador se edita desde su propio formulario."""
    env = entorno_contable_aislado
    banco_gl = _crear_gl_banco(env, f"1102-N{uuid4().hex[:5].upper()}")
    cuenta_bancaria = _crear_cuenta_bancaria(env, banco_gl, "Nota")
    with env.app.app_context():
        gasto = database.session.execute(select(Accounts).filter_by(entity="cacao", code="5201")).scalar_one_or_none()
        assert gasto is not None
        gasto_id = str(gasto.id)
        pago = PaymentEntry(
            company="cacao",
            payment_type="debit_note",
            bank_account_id=cuenta_bancaria,
            posting_date=date(2026, 5, 15),
            currency="NIO",
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            paid_amount=Decimal("15"),
            paid_from_account_id=banco_gl,
            paid_to_account_id=gasto_id,
            mode_of_payment="transfer",
            document_no=f"ND-EDIT-{uuid4().hex[:8]}",
            docstatus=0,
        )
        database.session.add(pago)
        database.session.commit()
        pago_id = str(pago.id)

    client = _client(env)
    formulario = client.get(f"/cash_management/payment/{pago_id}/edit")
    assert formulario.status_code == 200
    assert "Nota de Débito" in formulario.get_data(as_text=True) or "Cuenta Contable (Cargo / Gasto)" in formulario.get_data(
        as_text=True
    )

    response = client.post(
        f"/cash_management/payment/{pago_id}/edit",
        data={
            "version": _version(env, pago_id),
            "payment_payload": json.dumps(
                {
                    "payment_type": "debit_note",
                    "company": "cacao",
                    "bank_account_id": cuenta_bancaria,
                    "posting_date": "2026-05-15",
                    "paid_amount": "25",
                    "currency": "NIO",
                    "paid_to_account_id": gasto_id,
                    "remarks": "Nota editada",
                }
            ),
        },
    )

    assert response.status_code == 302, response.get_data(as_text=True)
    with env.app.app_context():
        pago = database.session.get(PaymentEntry, pago_id)
        assert pago.paid_amount == Decimal("25")
        assert pago.remarks == "Nota editada"
