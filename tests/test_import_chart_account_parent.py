# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#1063: imported account parents resolve to a valid catalog hierarchy."""

from __future__ import annotations

import csv
from uuid import uuid4

import pytest

from cacao_accounting.database import Accounts, Entity, database
from cacao_accounting.imports.adapters.chart_of_accounts import ChartOfAccountsAdapter
from cacao_accounting.imports.models import ImportBatch, ImportBatchError
from cacao_accounting.imports.services.import_service import ImportService


@pytest.fixture(name="chart_adapter")
def make_chart_adapter():
    """Create a fresh account catalog adapter for each validation case."""
    return ChartOfAccountsAdapter()


def _account(*, code: str, group: bool, active: bool = True, enabled: bool = True, entity: str = "cacao") -> Accounts:
    """Build one account with explicit hierarchy state."""
    return Accounts(
        entity=entity,
        code=code,
        name=f"Cuenta {code}",
        group=group,
        active=active,
        enabled=enabled,
        classification="asset",
    )


def _row(code: str, parent: str | None = None, group: str = "false") -> dict[str, str | None]:
    """Return one representative catalog row."""
    return {"codigo": code, "nombre": f"Cuenta {code}", "padre": parent, "grupo": group, "clasificacion": "asset"}


def test_existing_parent_must_be_active_and_a_group(app, chart_adapter):
    """Inactive or detail accounts cannot be used as imported parents."""
    suffix = uuid4().hex[:8]
    with app.app_context():
        inactive_code = f"I{suffix}"
        disabled_code = f"N{suffix}"
        detail_code = f"D{suffix}"
        group_code = f"G{suffix}"
        database.session.add(_account(code=inactive_code, group=True, active=False))
        database.session.add(_account(code=disabled_code, group=True, enabled=False))
        database.session.add(_account(code=detail_code, group=False))
        database.session.add(_account(code=group_code, group=True))
        database.session.commit()
        try:
            inactive_errors = chart_adapter.validate_document([_row(f"C{suffix}", inactive_code)], {"company_id": "cacao"})
            disabled_errors = chart_adapter.validate_document([_row(f"N{suffix}C", disabled_code)], {"company_id": "cacao"})
            detail_errors = chart_adapter.validate_document([_row(f"E{suffix}", detail_code)], {"company_id": "cacao"})
            group_errors = chart_adapter.validate_document([_row(f"V{suffix}", group_code)], {"company_id": "cacao"})
            assert inactive_errors == ["La cuenta padre debe estar activa."]
            assert disabled_errors == ["La cuenta padre debe estar activa."]
            assert detail_errors == ["La cuenta padre debe ser una cuenta de grupo."]
            assert group_errors == []
        finally:
            database.session.execute(
                database.delete(Accounts).where(Accounts.code.in_([inactive_code, disabled_code, detail_code, group_code]))
            )
            database.session.commit()


def test_existing_parent_from_another_company_is_not_resolved(app, chart_adapter):
    """A matching code in another company is not a valid parent reference."""
    suffix = uuid4().hex[:6]
    entity_code = f"x{suffix}"
    parent_code = f"P{suffix}"
    with app.app_context():
        foreign_entity = Entity(
            code=entity_code,
            name=f"Entidad {suffix}",
            company_name=f"Entidad {suffix}",
            tax_id=f"TAX-{suffix}",
            currency="NIO",
            enabled=True,
            status="default",
        )
        database.session.add(foreign_entity)
        database.session.commit()
        try:
            database.session.add(_account(code=parent_code, group=True, entity=entity_code))
            database.session.commit()
            errors = chart_adapter.validate_batch_documents({"1": [_row(f"C{suffix}", parent_code)]}, {"company_id": "cacao"})
            assert errors == ["La cuenta padre indicada no existe para la entidad seleccionada."]
        finally:
            database.session.execute(database.delete(Accounts).where(Accounts.entity == entity_code))
            database.session.execute(database.delete(Entity).where(Entity.code == entity_code))
            database.session.commit()


def test_imported_parent_must_be_group(app, chart_adapter):
    """A detail row in the same file cannot become another account's parent."""
    with app.app_context():
        rows = {"1": [_row("CHILD-1063", "PARENT-1063")], "2": [_row("PARENT-1063")]}
        assert chart_adapter.validate_batch_documents(rows, {"company_id": "cacao"}) == [
            "La cuenta padre debe ser una cuenta de grupo."
        ]


def test_duplicate_imported_parent_is_ambiguous(app, chart_adapter):
    """A parent code repeated in one file cannot resolve to an arbitrary row."""
    with app.app_context():
        rows = {
            "1": [_row("CHILD-1063", "PARENT-1063")],
            "2": [_row("PARENT-1063", group="si")],
            "3": [_row("PARENT-1063", group="si")],
        }
        assert chart_adapter.validate_batch_documents(rows, {"company_id": "cacao"}) == [
            "El código de cuenta padre aparece varias veces en el archivo."
        ]


def test_imported_parent_cycle_is_rejected(app, chart_adapter):
    """A cycle between rows in one file is rejected before any account is saved."""
    with app.app_context():
        rows = {"1": [_row("CYCLE-A-1063", "CYCLE-B-1063", "si")], "2": [_row("CYCLE-B-1063", "CYCLE-A-1063", "si")]}
        assert chart_adapter.validate_batch_documents(rows, {"company_id": "cacao"}) == [
            "La cuenta padre seleccionada genera un ciclo jerarquico."
        ]


def test_cycle_between_imported_and_existing_accounts_is_rejected(app, chart_adapter):
    """A legacy dangling parent cannot be completed into a cycle by an import."""
    suffix = uuid4().hex[:8]
    existing_code = f"X{suffix}"
    imported_code = f"A{suffix}"
    with app.app_context():
        database.session.add(_account(code=existing_code, group=True))
        database.session.flush()
        existing = database.session.execute(
            database.select(Accounts).filter_by(entity="cacao", code=existing_code)
        ).scalar_one()
        existing.parent = imported_code
        database.session.commit()
        try:
            rows = {"1": [_row(imported_code, existing_code, "si")]}
            assert chart_adapter.validate_document(rows["1"], {"company_id": "cacao"}) == []
            assert chart_adapter.validate_batch_documents(rows, {"company_id": "cacao"}) == [
                "La cuenta padre seleccionada genera un ciclo jerarquico."
            ]
        finally:
            database.session.execute(
                database.delete(Accounts).where(Accounts.entity == "cacao", Accounts.code == existing_code)
            )
            database.session.commit()


def test_import_validation_rejects_invalid_parent_before_persisting_accounts(app, tmp_path):
    """The active import workflow blocks an invalid hierarchy before execution."""
    suffix = uuid4().hex[:8]
    child_code = f"C{suffix}"
    parent_code = f"P{suffix}"
    source_path = tmp_path / "accounts.csv"
    with source_path.open("w", encoding="utf-8", newline="") as source:
        writer = csv.writer(source)
        writer.writerow(ChartOfAccountsAdapter.columns)
        writer.writerow([child_code, "Cuenta hija", parent_code, "false", "", "asset", ""])
        writer.writerow([parent_code, "Cuenta padre", "", "false", "", "asset", ""])

    with app.app_context():
        batch = ImportBatch(
            company_id="cacao",
            record_type="chart_of_accounts",
            source_format="csv",
            source_filename=source_path.name,
            source_path=str(source_path),
            import_status=1,
        )
        database.session.add(batch)
        database.session.commit()
        try:
            assert ImportService().validate(batch.id)
            assert batch.import_status == 2
            business_errors = (
                database.session.execute(
                    database.select(ImportBatchError).filter_by(batch_id=batch.id, error_type="BUSINESS_RULE")
                )
                .scalars()
                .all()
            )
            assert len(business_errors) == 1
            assert business_errors[0].message == "La cuenta padre debe ser una cuenta de grupo."
            imported_accounts = (
                database.session.execute(
                    database.select(Accounts).where(Accounts.entity == "cacao", Accounts.code.in_([child_code, parent_code]))
                )
                .scalars()
                .all()
            )
            assert imported_accounts == []
        finally:
            database.session.delete(batch)
            database.session.commit()


def test_execution_persists_child_before_its_imported_parent(app, tmp_path):
    """A valid out-of-order hierarchy resolves during preflight and persists intact."""
    suffix = uuid4().hex[:8]
    child_code = f"C{suffix}"
    parent_code = f"P{suffix}"
    source_path = tmp_path / "accounts_out_of_order.csv"
    with source_path.open("w", encoding="utf-8", newline="") as source:
        writer = csv.writer(source)
        writer.writerow(ChartOfAccountsAdapter.columns)
        writer.writerow([child_code, "Cuenta hija", f" {parent_code} ", "false", "NIO", "asset", ""])
        writer.writerow([f" {parent_code} ", "Cuenta padre", "", "sí", "NIO", "asset", ""])

    with app.app_context():
        batch = ImportBatch(
            company_id="cacao",
            record_type="chart_of_accounts",
            source_format="csv",
            source_filename=source_path.name,
            source_path=str(source_path),
            import_status=1,
        )
        database.session.add(batch)
        database.session.commit()
        try:
            service = ImportService()
            assert service.validate(batch.id)
            assert batch.import_status == 3
            assert service.execute(batch.id)

            child = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code=child_code)).scalar_one()
            parent = database.session.execute(
                database.select(Accounts).filter_by(entity="cacao", code=parent_code)
            ).scalar_one()
            database.session.refresh(batch)
            assert child.parent == parent.code
            assert parent.group is True
            assert batch.import_status == 5
        finally:
            database.session.execute(
                database.delete(Accounts).where(Accounts.entity == "cacao", Accounts.code.in_([child_code, parent_code]))
            )
            database.session.delete(batch)
            database.session.commit()


def test_import_rechecks_parent_after_preflight(app, chart_adapter):
    """A parent demoted after preflight cannot acquire an imported child."""
    suffix = uuid4().hex[:8]
    parent_code, child_code = f"P{suffix}", f"C{suffix}"
    with app.app_context():
        parent = _account(code=parent_code, group=True)
        database.session.add(parent)
        database.session.commit()
        row = _row(child_code, parent_code)
        assert chart_adapter.validate_document([row], {"company_id": "cacao"}) == []
        parent.group = False
        database.session.commit()
        child = chart_adapter.build_document([row], {"company_id": "cacao"})
        with pytest.raises(ValueError, match="cuenta de grupo"):
            chart_adapter.persist_document(child)
        database.session.rollback()
        assert (
            database.session.execute(
                database.select(Accounts.id).filter_by(entity="cacao", code=child_code)
            ).scalar_one_or_none()
            is None
        )
        database.session.delete(parent)
        database.session.commit()
