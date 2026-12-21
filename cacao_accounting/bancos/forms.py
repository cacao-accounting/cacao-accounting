# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Formularios web del modulo de bancos."""

from cacao_accounting.i18n import _l
from flask_wtf import FlaskForm
from wtforms import BooleanField, SelectField, StringField, TextAreaField
from wtforms.validators import DataRequired, Length, Optional

_LABEL_COMPANY = _l("Compañía")


class FormularioBanco(FlaskForm):
    """Formulario para crear o editar un banco."""

    name = StringField(
        _l("Nombre"),
        validators=[DataRequired(message=_l("Este campo es obligatorio."))],
    )
    swift_code = StringField(
        _l("Código SWIFT"),
        validators=[
            Optional(),
            Length(max=20, message=_l("El código SWIFT no puede superar los 20 caracteres.")),
        ],
    )


class FormularioCuentaBancaria(FlaskForm):
    """Formulario para crear o editar una cuenta bancaria/caja."""

    bank_id = SelectField(_l("Banco"), choices=[], validators=[Optional()])
    company = SelectField(_LABEL_COMPANY, choices=[], validators=[DataRequired()])
    account_kind = SelectField(
        _l("Tipo"),
        choices=[("bank", _l("Cuenta bancaria")), ("cash", _l("Caja (efectivo)"))],
        validators=[DataRequired()],
        default="bank",
    )
    account_name = StringField(
        _l("Nombre de Cuenta"),
        validators=[
            DataRequired(message=_l("Este campo es obligatorio.")),
            Length(max=150, message=_l("El nombre de la cuenta no puede superar los 150 caracteres.")),
        ],
    )
    account_no = StringField(
        _l("Número de Cuenta"),
        validators=[Optional(), Length(max=50, message=_l("El número de cuenta no puede superar los 50 caracteres."))],
    )
    iban = StringField(
        _l("IBAN"),
        validators=[Optional(), Length(max=50, message=_l("El IBAN no puede superar los 50 caracteres."))],
    )
    currency = SelectField(_l("Moneda"), choices=[])
    gl_account_id = SelectField(_l("Cuenta contable"), choices=[], validators=[Optional()])
    default_naming_series_id = SelectField(_l("Serie interna para pagos"), choices=[], validators=[Optional()])
    default_external_counter_id = SelectField(_l("Chequera"), choices=[], validators=[Optional()])


class FormularioCajaChica(FlaskForm):
    """Formulario para crear o editar una caja chica."""

    company = SelectField(_LABEL_COMPANY, choices=[], validators=[DataRequired()])
    name = StringField(_l("Nombre"), validators=[DataRequired()])
    account_id = SelectField(_l("Cuenta contable de Caja Chica"), choices=[], validators=[Optional()])
    currency = SelectField(_l("Moneda"), choices=[])
    custodian_id = SelectField(_l("Responsable"), choices=[], validators=[Optional()])
    float_amount = StringField(_l("Fondo autorizado"))
    overdraft_limit = StringField(_l("Límite de sobregiro"))
    is_default = BooleanField(_l("Predeterminada"), default=False)
    is_active = BooleanField(_l("Activa"), default=True)
    notes = TextAreaField(_l("Notas"), validators=[Optional()])


class FormularioPettyCashVoucher(FlaskForm):
    """Formulario para crear un vale de caja chica (control de efectivo, no postea al GL)."""

    company = SelectField(_LABEL_COMPANY, choices=[], validators=[DataRequired()])
    petty_cash_id = SelectField(_l("Caja Chica"), choices=[], validators=[DataRequired()])
    naming_series = SelectField(_l("Serie"), choices=[], validators=[Optional()])
    posting_date = StringField(_l("Fecha"))
    delivered_to = StringField(_l("Entregado a"))
    concept = StringField(_l("Concepto"), validators=[DataRequired()])
    amount = StringField(_l("Importe"), validators=[DataRequired()])
    cost_center_code = SelectField(_l("Centro de costo"), choices=[], validators=[Optional()])
    unit_code = SelectField(_l("Unidad de negocio"), choices=[], validators=[Optional()])
    project_code = SelectField(_l("Proyecto"), choices=[], validators=[Optional()])
    comments = TextAreaField(_l("Comentario"), validators=[Optional()])


class FormularioPettyCashExpense(FlaskForm):
    """Formulario para crear un gasto de caja chica (si genera asiento contable)."""

    company = SelectField(_LABEL_COMPANY, choices=[], validators=[DataRequired()])
    petty_cash_id = SelectField(_l("Caja Chica"), choices=[], validators=[DataRequired()])
    naming_series = SelectField(_l("Serie"), choices=[], validators=[Optional()])
    voucher_id = SelectField(_l("Vale origen"), choices=[], validators=[Optional()])
    posting_date = StringField(_l("Fecha"))
    beneficiary = StringField(_l("Beneficiario / Proveedor"))
    concept = StringField(_l("Concepto"), validators=[DataRequired()])
    expense_account_code = SelectField(_l("Cuenta de gasto"), choices=[], validators=[DataRequired()])
    amount = StringField(_l("Importe"), validators=[DataRequired()])
    transaction_currency = SelectField(_l("Moneda del gasto"), choices=[], validators=[Optional()])
    exchange_rate = StringField(_l("Tasa de cambio"), validators=[Optional()])
    withholding_rule_id = SelectField(_l("Retención"), choices=[], validators=[Optional()])
    cost_center_code = SelectField(_l("Centro de costo"), choices=[], validators=[DataRequired()])
    unit_code = SelectField(_l("Unidad de negocio"), choices=[], validators=[Optional()])
    project_code = SelectField(_l("Proyecto"), choices=[], validators=[Optional()])
    remarks = TextAreaField(_l("Observaciones"), validators=[Optional()])
