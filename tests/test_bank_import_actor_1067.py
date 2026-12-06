# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#1067: las importaciones bancarias conservan y validan al actor solicitante."""

from datetime import date
from decimal import Decimal
from threading import Thread as RealThread

import pytest
from sqlalchemy import inspect

from cacao_accounting.bancos.reconciliation_service import BankCandidate
from cacao_accounting.database import (
    Bank,
    BankAccount,
    BankMatchingRule,
    BankTransaction,
    ReconciliationItem,
    User,
    database,
)
from cacao_accounting.imports.adapters.bank_statement import BankStatementAdapter
from cacao_accounting.imports.models import ImportBatch, ImportBatchError
from cacao_accounting.imports.readers.base import TabularBook
from cacao_accounting.imports.services import import_service as import_service_module


def test_documento_bancario_conserva_actor_en_cada_fila(app) -> None:
    """El adaptador asocia cada movimiento con el actor y lote de origen."""
    with app.app_context():
        if database.session.get(BankAccount, "cuenta-1067") is None:
            bank = Bank(name="Banco actor 1067", is_active=True)
            database.session.add(bank)
            database.session.flush()
            database.session.add(
                BankAccount(
                    id="cuenta-1067",
                    bank_id=bank.id,
                    company="cacao",
                    account_name="Cuenta actor 1067",
                    currency="NIO",
                    is_active=True,
                )
            )
            database.session.commit()
    actor_id = "solicitante-1067"
    rows = [
        {
            "bank_account_id": "cuenta-1067",
            "posting_date": date(2026, 5, 15),
            "reference_number": f"REF-{index}",
            "deposit": Decimal("1"),
        }
        for index in range(2)
    ]

    document = BankStatementAdapter().build_document(
        rows,
        {"company_id": "cacao", "created_by": actor_id, "import_batch_id": "batch-1067", "import_fingerprint": "hash"},
    )

    assert len(document) == 2
    assert {row["actor_id"] for row in document} == {actor_id}
    assert {row["import_batch_id"] for row in document} == {"batch-1067"}


@pytest.mark.parametrize("row_count", [100, 101])
def test_importacion_transfiere_actor_al_worker_sync_y_async(entorno_contable_aislado, monkeypatch, row_count: int) -> None:
    """El worker recibe created_by tanto dentro como fuera del umbral síncrono."""
    app = entorno_contable_aislado.app
    captured: list[dict] = []
    actor_id = str(inspect(entorno_contable_aislado.admin_user).identity[0])

    class Reader:
        def read(self, _source_path: str) -> TabularBook:
            return TabularBook(
                columns=BankStatementAdapter.columns,
                rows=[["cuenta", "2026-05-15", f"REF-{index}", "", "1", ""] for index in range(row_count)],
            )

    class JoinedThread:
        def __init__(self, *, target, args, daemon):
            self.target = target
            self.args = args
            self.daemon = daemon

        def start(self) -> None:
            worker = RealThread(target=self.target, args=self.args, daemon=self.daemon)
            worker.start()
            worker.join(timeout=30)
            assert not worker.is_alive()

    service = import_service_module.ImportService()

    def capture_context(_batch, _batch_id, _adapter, docs, context):
        captured.append(context)
        return sum(len(rows) for rows in docs.values()), 0

    monkeypatch.setattr(service, "_get_reader", lambda _format: Reader())
    monkeypatch.setattr(service, "_collect_business_errors", lambda *_args: 0)
    monkeypatch.setattr(service, "_process_all_documents", capture_context)
    if row_count > import_service_module.IMPORT_SYNC_MAX_ROWS:
        monkeypatch.setattr(import_service_module.threading, "Thread", JoinedThread)

    with app.app_context():
        batch = ImportBatch(
            company_id="cacao",
            record_type="bank_statement",
            source_format="csv",
            source_path="unused.csv",
            import_status=3,
            created_by=actor_id,
        )
        database.session.add(batch)
        database.session.commit()
        batch_id = str(batch.id)

        assert service.execute(batch_id)

    assert len(captured) == 1
    assert captured[0]["created_by"] == actor_id
    assert captured[0]["import_batch_id"] == batch_id


def test_fallo_de_autorizacion_deja_movimiento_pendiente_y_registra_error(entorno_contable_aislado, monkeypatch) -> None:
    """Una revocación posterior al envío no pierde el movimiento ni oculta el rechazo."""
    from cacao_accounting.bancos import statement_service
    from cacao_accounting import runtime_mode

    app = entorno_contable_aislado.app
    monkeypatch.setattr(runtime_mode, "is_desktop_mode", lambda: False)
    monkeypatch.setattr(
        statement_service,
        "find_bank_reconciliation_candidates",
        lambda *_args, **_kwargs: [
            BankCandidate(
                reference_type="payment_entry",
                reference_id="missing-payment",
                amount=Decimal("100"),
                posting_date=date(2026, 5, 15),
                reference_no="PAY-1067",
                score=100,
                status="exact",
            )
        ],
    )

    with app.app_context():
        actor_id = str(inspect(entorno_contable_aislado.admin_user).identity[0])
        revoked_actor = database.session.get(User, actor_id)
        assert revoked_actor is not None
        revoked_actor.active = False
        bank = Bank(name="Banco importación 1067", is_active=True)
        database.session.add(bank)
        database.session.flush()
        account = BankAccount(
            bank_id=bank.id,
            company="cacao",
            account_name="Cuenta importación 1067",
            account_no="IMPORT-1067",
            currency="NIO",
            is_active=True,
        )
        database.session.add(account)
        database.session.add(
            BankMatchingRule(
                company="cacao",
                bank_account_id=account.id,
                name="Regla de importación 1067",
                days_tolerance=0,
                amount_tolerance=Decimal("0"),
                priority=1,
                is_active=True,
                auto_reconcile=True,
            )
        )
        batch = ImportBatch(company_id="cacao", record_type="bank_statement", created_by=actor_id)
        database.session.add(batch)
        database.session.flush()
        batch_id = str(batch.id)
        document = BankStatementAdapter().build_document(
            [
                {
                    "bank_account_id": account.id,
                    "posting_date": date(2026, 5, 15),
                    "reference_number": "REF-1067",
                    "deposit": Decimal("100"),
                }
            ],
            {
                "company_id": "cacao",
                "created_by": actor_id,
                "import_batch_id": batch_id,
                "import_fingerprint": "hash-1067",
            },
        )

        BankStatementAdapter().persist_document(document)
        database.session.commit()

        transaction = database.session.execute(
            database.select(BankTransaction).filter_by(reference_number="REF-1067")
        ).scalar_one()
        error = database.session.execute(
            database.select(ImportBatchError).filter_by(batch_id=batch_id, error_type="AUTO_RECONCILIATION")
        ).scalar_one()

        assert transaction.is_reconciled is False
        assert error.document_ref == transaction.id
        assert error.message == "No tiene autorización para preparar esta operación."
        assert (
            database.session.execute(
                database.select(ReconciliationItem).filter_by(source_type="bank_transaction", source_id=transaction.id)
            ).scalar_one_or_none()
            is None
        )
