# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Matching configuration writers reject unknown enum values."""

import re
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from cacao_accounting.control_review_service import _execute
from cacao_accounting.database import Modules, PurchaseMatchingConfig, SalesMatchingConfig, User, database
from cacao_accounting.matching_config_service import update_matching_config

_CONFIG_CASES = (
    ("purchase", PurchaseMatchingConfig, "matching_type", "nonsense-mode"),
    ("purchase", PurchaseMatchingConfig, "price_tolerance_type", "typo-percentage"),
    ("purchase", PurchaseMatchingConfig, "qty_tolerance_type", "nonsense"),
    ("purchase", PurchaseMatchingConfig, "matching_type", ["3-way"]),
    ("sales", SalesMatchingConfig, "matching_type", "nonsense-mode"),
    ("sales", SalesMatchingConfig, "price_tolerance_type", "typo-percentage"),
)
_NUMERIC_CASES = (
    (
        "purchase",
        PurchaseMatchingConfig,
        "price_tolerance_value",
        "-1",
        "El campo price_tolerance_value no puede ser negativo.",
    ),
    (
        "purchase",
        PurchaseMatchingConfig,
        "qty_tolerance_value",
        "Infinity",
        "El campo qty_tolerance_value debe ser un número finito.",
    ),
    (
        "purchase",
        PurchaseMatchingConfig,
        "price_tolerance_value",
        "1.23456",
        "El campo price_tolerance_value admite como máximo 4 decimales.",
    ),
    (
        "sales",
        SalesMatchingConfig,
        "price_tolerance_value",
        "NaN",
        "El campo price_tolerance_value debe ser un número finito.",
    ),
    (
        "sales",
        SalesMatchingConfig,
        "price_tolerance_value",
        "1000000",
        "El campo price_tolerance_value excede la precisión admitida.",
    ),
)


def _config_values(model: str) -> dict[str, object]:
    """Return valid representative values for a matching configuration."""
    values: dict[str, object] = {
        "matching_type": "3-way",
        "price_tolerance_type": "percentage",
        "price_tolerance_value": "0",
        "allow_price_difference": False,
    }
    if model == "purchase":
        values.update(
            qty_tolerance_type="percentage",
            qty_tolerance_value="0",
            require_purchase_order=True,
            bridge_account_required=False,
            auto_reconcile=False,
        )
    else:
        values["require_sales_order"] = True
        values["allow_invoice_without_stock"] = False
    return values


def _matching_config_admin_client(app, user_id: str):
    """Authenticate an isolated client as the configured system administrator."""
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = user_id
        session["_fresh"] = True
    return client


def _matching_config_post_values(model: str, company: str, field: str, value: str) -> dict[str, object]:
    """Build a complete valid admin payload with one overridden value."""
    values = _config_values(model)
    values.update(company=company, config_form="complete")
    if model == "purchase":
        values["apply_advances_automatically"] = False
    for key, actual in tuple(values.items()):
        if isinstance(actual, bool):
            values[key] = "on" if actual else "_no"
    values[field] = value
    return values


def _assert_admin_post_reports_validation(client, path: str, payload: dict[str, object], messages: tuple[str, ...]) -> None:
    """Verify the admin route redirects with a translated validation message."""
    response = client.post(path, data=payload)
    assert response.status_code == 302
    page = client.get(response.headers["Location"])
    assert page.status_code == 200
    assert any(message in page.get_data(as_text=True) for message in messages)


def _assert_invalid_matching_admin_post(app, path: str, case: tuple[str, type, str, str], messages: tuple[str, ...]) -> None:
    """Check an invalid admin payload reports its error and leaves the config unchanged."""
    model, config_model, field, invalid_value = case
    previous_desktop = app.config.get("MODO_ESCRITORIO")
    app.config["MODO_ESCRITORIO"] = True
    company = "cacao"
    try:
        with app.app_context():
            if database.session.execute(select(Modules).filter_by(module="admin")).scalar_one_or_none() is None:
                database.session.add(Modules(module="admin", default=False, enabled=True))
                database.session.commit()
            config = database.session.execute(select(config_model).filter_by(company=company)).scalar_one_or_none()
            before = (
                None
                if config is None
                else {column.key: getattr(config, column.key) for column in config_model.__table__.columns}
            )
            admin_id = database.session.execute(select(User.id).filter_by(user="admin")).scalar_one()
        client = _matching_config_admin_client(app, admin_id)
        payload = _matching_config_post_values(model, company, field, invalid_value)
        _assert_admin_post_reports_validation(client, path, payload, messages)
        with app.app_context():
            database.session.expire_all()
            config = database.session.execute(select(config_model).filter_by(company=company)).scalar_one_or_none()
            if before is None:
                assert config is None
            else:
                assert {column.key: getattr(config, column.key) for column in config_model.__table__.columns} == before
    finally:
        app.config["MODO_ESCRITORIO"] = previous_desktop


@pytest.mark.parametrize("case", _CONFIG_CASES)
@pytest.mark.usefixtures("entorno_contable")
def test_matching_config_rejects_unknown_enum_without_mutation(app, case):
    """Direct writes reject unknown modes before changing persisted configuration."""
    model, config_model, field, invalid_value = case
    previous_desktop = app.config.get("MODO_ESCRITORIO")
    app.config["MODO_ESCRITORIO"] = True
    company = "cacao"
    try:
        with app.app_context():
            config = database.session.execute(select(config_model).filter_by(company=company)).scalar_one_or_none()
            if config is None:
                config = config_model(company=company)
                database.session.add(config)
                database.session.flush()
            before = {key: getattr(config, key) for key in _config_values(model)}
            values = _config_values(model)
            values[field] = invalid_value

            with pytest.raises(ValueError, match="configuración de matching no es válido"):
                update_matching_config(model, company, values)

            database.session.refresh(config)
            assert {key: getattr(config, key) for key in before} == before
    finally:
        app.config["MODO_ESCRITORIO"] = previous_desktop


@pytest.mark.parametrize("case", _CONFIG_CASES)
@pytest.mark.usefixtures("entorno_contable")
def test_independent_approval_reuses_enum_validation(app, case):
    """Approval execution cannot bypass the shared service's enum allowlist."""
    model, config_model, field, invalid_value = case
    previous_desktop = app.config.get("MODO_ESCRITORIO")
    app.config["MODO_ESCRITORIO"] = True
    company = "cacao"
    try:
        with app.app_context():
            config = database.session.execute(select(config_model).filter_by(company=company)).scalar_one_or_none()
            if config is None:
                config = config_model(company=company)
                database.session.add(config)
                database.session.flush()
            before = {key: getattr(config, key) for key in _config_values(model)}
            values = _config_values(model)
            values[field] = invalid_value
            request = SimpleNamespace(
                document_type="config_change",
                company_id=company,
                review_payload={"model": model, "after": values, "before": before},
            )
            reviewer = SimpleNamespace(id="independent-reviewer")

            with pytest.raises(ValueError, match="configuración de matching no es válido"):
                _execute(request, reviewer)

            database.session.refresh(config)
            assert {key: getattr(config, key) for key in before} == before
    finally:
        app.config["MODO_ESCRITORIO"] = previous_desktop


@pytest.mark.parametrize(
    ("model", "config_model", "field", "accepted_values"),
    [
        ("purchase", PurchaseMatchingConfig, "matching_type", ("2-way", "3-way")),
        ("sales", SalesMatchingConfig, "matching_type", ("2-way", "3-way")),
        ("purchase", PurchaseMatchingConfig, "price_tolerance_type", ("percentage", "absolute")),
        ("sales", SalesMatchingConfig, "price_tolerance_type", ("percentage", "absolute")),
        ("purchase", PurchaseMatchingConfig, "qty_tolerance_type", ("percentage", "absolute")),
    ],
)
@pytest.mark.usefixtures("entorno_contable")
def test_matching_config_accepts_declared_enum_values(app, model, config_model, field, accepted_values):
    """Every enum option exposed by purchase or sales matching remains accepted."""
    previous_desktop = app.config.get("MODO_ESCRITORIO")
    app.config["MODO_ESCRITORIO"] = True
    company = "cacao"
    try:
        with app.app_context():
            config = database.session.execute(select(config_model).filter_by(company=company)).scalar_one_or_none()
            if config is None:
                config = config_model(company=company)
                database.session.add(config)
                database.session.flush()
            transaction = database.session.begin_nested()
            try:
                for value in accepted_values:
                    values = _config_values(model)
                    values[field] = value
                    updated = update_matching_config(model, company, values)
                    assert getattr(updated, field) == value
                    database.session.expire(config, [field])
                    assert getattr(config, field) == value
            finally:
                transaction.rollback()
    finally:
        app.config["MODO_ESCRITORIO"] = previous_desktop


@pytest.mark.parametrize("case", _NUMERIC_CASES)
@pytest.mark.usefixtures("entorno_contable")
def test_matching_config_rejects_invalid_numeric_tolerance_without_mutation(app, case):
    """Tolerance bounds reject negative, non-finite, and unrepresentable values."""
    model, config_model, field, invalid_value, expected_error = case
    previous_desktop = app.config.get("MODO_ESCRITORIO")
    app.config["MODO_ESCRITORIO"] = True
    company = "cacao"
    try:
        with app.app_context():
            config = database.session.execute(select(config_model).filter_by(company=company)).scalar_one_or_none()
            if config is None:
                config = config_model(company=company)
                database.session.add(config)
                database.session.flush()
            original_value = getattr(config, field)
            values = _config_values(model)
            values[field] = invalid_value

            with pytest.raises(ValueError, match=re.escape(expected_error)):
                update_matching_config(model, company, values)

            database.session.refresh(config)
            assert getattr(config, field) == original_value
    finally:
        app.config["MODO_ESCRITORIO"] = previous_desktop


@pytest.mark.parametrize("case", _NUMERIC_CASES)
@pytest.mark.usefixtures("entorno_contable")
def test_matching_config_approval_rejects_invalid_numeric_tolerance(app, case):
    """Independent approval cannot bypass tolerance domain validation."""
    model, config_model, field, invalid_value, expected_error = case
    previous_desktop = app.config.get("MODO_ESCRITORIO")
    app.config["MODO_ESCRITORIO"] = True
    values = _config_values(model)
    values[field] = invalid_value
    request = SimpleNamespace(
        document_type="config_change",
        company_id="cacao",
        review_payload={"model": model, "after": values, "before": _config_values(model)},
    )
    reviewer = SimpleNamespace(id="independent-reviewer")
    try:
        with app.app_context():
            config = database.session.execute(select(config_model).filter_by(company="cacao")).scalar_one_or_none()
            if config is None:
                config = config_model(company="cacao")
                database.session.add(config)
                database.session.flush()
            before = {key: getattr(config, key) for key in _config_values(model)}
            with pytest.raises(ValueError, match=re.escape(expected_error)):
                _execute(request, reviewer)
            database.session.refresh(config)
            assert {key: getattr(config, key) for key in before} == before
    finally:
        app.config["MODO_ESCRITORIO"] = previous_desktop


@pytest.mark.parametrize(
    ("path", "case", "messages"),
    [
        (
            "/settings/purchase-reconciliation",
            ("purchase", PurchaseMatchingConfig, "price_tolerance_value", "-1"),
            (
                "El campo price_tolerance_value no puede ser negativo.",
                "The price_tolerance_value field cannot be negative.",
            ),
        ),
        (
            "/settings/purchase-reconciliation",
            ("purchase", PurchaseMatchingConfig, "qty_tolerance_value", "Infinity"),
            (
                "El campo qty_tolerance_value debe ser un número finito.",
                "The qty_tolerance_value field must be a finite number.",
            ),
        ),
        (
            "/settings/sales-matching",
            ("sales", SalesMatchingConfig, "price_tolerance_value", "NaN"),
            (
                "El campo price_tolerance_value debe ser un número finito.",
                "The price_tolerance_value field must be a finite number.",
            ),
        ),
        (
            "/settings/purchase-reconciliation",
            ("purchase", PurchaseMatchingConfig, "price_tolerance_value", "no-es-numero"),
            (
                "El campo price_tolerance_value debe ser un número válido.",
                "The price_tolerance_value field must be a valid number.",
            ),
        ),
        (
            "/settings/purchase-reconciliation",
            ("purchase", PurchaseMatchingConfig, "qty_tolerance_value", "no-es-numero"),
            (
                "El campo qty_tolerance_value debe ser un número válido.",
                "The qty_tolerance_value field must be a valid number.",
            ),
        ),
        (
            "/settings/sales-matching",
            ("sales", SalesMatchingConfig, "price_tolerance_value", "no-es-numero"),
            (
                "El campo price_tolerance_value debe ser un número válido.",
                "The price_tolerance_value field must be a valid number.",
            ),
        ),
    ],
)
@pytest.mark.usefixtures("entorno_contable")
def test_matching_config_admin_post_rejects_invalid_numeric_value(app, path, case, messages):
    """The real admin POST translates numeric failures to a redirect, not HTTP 500."""
    _assert_invalid_matching_admin_post(app, path, case, messages)
