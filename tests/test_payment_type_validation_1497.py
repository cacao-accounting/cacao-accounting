# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1497: el builder de pagos rechaza tipos fuera de PAYMENT_TYPES.

Un tipo desconocido no debe persistir un borrador sin dirección contable ni
importe pagado/cobrado.
"""

from __future__ import annotations

import pytest

from cacao_accounting.bancos import services as payment_services
from cacao_accounting.database import PaymentEntry, database

PAYMENT_TYPES = ("pay", "receive", "internal_transfer", "debit_note", "credit_note")


@pytest.mark.parametrize("payment_type", PAYMENT_TYPES)
def test_acepta_los_cinco_tipos_admitidos(payment_type):
    """Los tipos documentados conservan su valor normalizado."""
    assert payment_services._validated_payment_type(payment_type) == payment_type


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("PAY", "pay"),
        (" Receive ", "receive"),
        ("internal_transfer", "internal_transfer"),
        ("debit_note", "debit_note"),
        ("credit_note", "credit_note"),
    ],
)
def test_normaliza_mayusculas_y_espacios(raw, expected):
    """El tipo se compara en minúsculas y sin espacios."""
    assert payment_services._validated_payment_type(raw) == expected


@pytest.mark.parametrize("raw", ["", None])
def test_tipo_ausente_conserva_el_default_de_cobro(raw):
    """Sin tipo explícito se mantiene el comportamiento previo de cobro."""
    assert payment_services._validated_payment_type(raw) == "receive"


@pytest.mark.parametrize("raw", ["bogus", "transfer", "payment", "refund"])
def test_rechaza_tipos_desconocidos(raw):
    """Un valor arbitrario no se convierte en un pago sin contabilidad."""
    with pytest.raises(ValueError, match="no es válido"):
        payment_services._validated_payment_type(raw)


def test_builder_rechaza_el_tipo_sin_persistir_borrador(entorno_contable):
    """Un tipo sin dirección contable no debe dejar un borrador guardado."""
    with entorno_contable.app.app_context():
        before = database.session.scalar(database.select(database.func.count()).select_from(PaymentEntry))
        with pytest.raises(ValueError, match="bogus"):
            payment_services._build_payment_from_payload({"payment_type": "bogus"})
        database.session.expire_all()
        after = database.session.scalar(database.select(database.func.count()).select_from(PaymentEntry))

    assert after == before


def test_el_mensaje_de_tipo_invalido_resuelve_en_ingles():
    """#1497: el error visible tiene traducción en el catálogo compilado."""
    from gettext import GNUTranslations
    from pathlib import Path

    mo_path = Path("cacao_accounting/translations/en/LC_MESSAGES/messages.mo")
    assert mo_path.is_file()
    with mo_path.open("rb") as handle:
        catalog = GNUTranslations(handle)

    msgid = "El tipo de pago '%(payment_type)s' no es válido."
    assert catalog.gettext(msgid) == "The payment type '%(payment_type)s' is not valid."
