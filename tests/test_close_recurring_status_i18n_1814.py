# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#1814: los estados del cierre mensual y los recurrentes se localizan.

Las pantallas mostraban identificadores internos (`open`, `in_progress`,
`ledger_integrity`, `passed`, `draft`, `reversed`, ...). La regresión verifica
que el catálogo inglés cubre las etiquetas y que el render de referencia no
expone los códigos internos.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from uuid import uuid4

import pytest
from flask_babel import force_locale

from cacao_accounting import create_app
from cacao_accounting.config import configuracion
from cacao_accounting.contabilidad.recurring_journal_service import recurring_frequency_label
from cacao_accounting.database import (
    AccountingPeriod,
    Book,
    Currency,
    Entity,
    Modules,
    RecurringJournalApplication,
    RecurringJournalTemplate,
    Roles,
    RolesAccess,
    RolesUser,
    User,
    UserCompanyAccess,
    database,
)
from cacao_accounting.i18n import _

RAIZ = Path(__file__).resolve().parent.parent
CATALOGO = RAIZ / "cacao_accounting" / "translations" / "en" / "LC_MESSAGES" / "messages.po"

ETIQUETAS_CIERRE = {
    "Abierto": "Open",
    "En progreso": "In progress",
    "Cerrado": "Closed",
    "Aprobado": "Approved",
    "Fallido": "Failed",
    "Omitido": "Skipped",
    "Pendiente": "Pending",
    "Aplicar comprobantes recurrentes": "Post recurring journal entries",
    "Revaluación cambiaria": "Exchange revaluation",
    "Capitalización de proyectos": "Project capitalization",
    "Integridad contable": "Ledger integrity",
    "Integridad de submayores": "Subledger integrity",
}

ETIQUETAS_RECURRENTE = {
    "Borrador": "Draft",
    "Aprobado": "Approved",
    "Cancelada": "Cancelled",
    "Completado": "Completed",
    "Aplicada": "Applied",
    "Pendiente": "Pending",
    "Fallida": "Failed",
    "Revertida": "Reversed",
    "Omitida": "Skipped",
}


def _entrada_catalogo(msgid: str) -> str | None:
    """Devuelve el msgstr activo de un msgid, o None si no existe."""
    contenido = CATALOGO.read_text(encoding="utf-8")
    marcador = f'msgid "{msgid}"\nmsgstr '
    inicio = contenido.find(marcador)
    if inicio < 0:
        return None
    inicio += len(marcador)
    fin = contenido.find("\n", inicio)
    return contenido[inicio:fin].strip().strip('"')


@pytest.mark.parametrize("msgid,esperado", sorted(ETIQUETAS_CIERRE.items()))
def test_catalogo_ingles_cubre_etiquetas_del_cierre(msgid, esperado):
    """Cada etiqueta visible del asistente tiene traducción inglesa activa."""
    assert _entrada_catalogo(msgid) == esperado


@pytest.mark.parametrize("msgid,esperado", sorted(ETIQUETAS_RECURRENTE.items()))
def test_catalogo_ingles_cubre_etiquetas_de_recurrentes(msgid, esperado):
    """Los estados de plantilla e historial recurrente tienen traducción activa."""
    assert _entrada_catalogo(msgid) == esperado


@pytest.fixture
def escenario_recurrente():
    """App con una plantilla recurrente aprobada y una aplicación revertida."""
    application = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "WTF_CSRF_ENABLED": False,
            "TESTING": True,
            "MODO_ESCRITORIO": False,
        }
    )
    suffix = uuid4().hex[:6].upper()
    with application.app_context():
        database.create_all()
        database.session.add_all(
            [
                Currency(code="NIO", name="Córdoba", decimals=2, active=True, default=True),
                Modules(module="accounting", default=True, enabled=True),
                Entity(code="cacao", name="Cacao", company_name="Cacao SA", tax_id="J-1", currency="NIO", enabled=True),
            ]
        )
        database.session.flush()
        modulo = database.session.execute(database.select(Modules).filter_by(module="accounting")).scalar_one()
        user_id = f"user-{suffix}"
        role = Roles(name=f"rol-{suffix}", note="recurrentes")
        database.session.add_all(
            [
                User(id=user_id, user=user_id, name="Contador", password=b"unused", active=True, company="cacao"),
                role,
            ]
        )
        database.session.flush()
        database.session.add_all(
            [
                RolesAccess(rol_id=role.id, module_id=modulo.id, access=True, view=True, edit=True),
                RolesUser(user_id=user_id, role_id=role.id, active=True),
                UserCompanyAccess(user_id=user_id, company_code="cacao"),
            ]
        )
        libro = Book(
            code=f"L{suffix}"[:10],
            name="Libro recurrente",
            entity="cacao",
            currency="NIO",
            status="activo",
            is_primary=True,
        )
        database.session.add(libro)
        database.session.flush()
        plantilla = RecurringJournalTemplate(
            code=f"REC-{suffix}",
            name="Plantilla recurrente",
            company="cacao",
            status="approved",
            frequency="monthly",
            start_date=date(2026, 1, 1),
            end_date=date(2026, 12, 31),
            ledger_id=libro.id,
            book_codes=f'["{libro.id}"]',
            currency="NIO",
        )
        database.session.add(plantilla)
        periodo = AccountingPeriod(
            entity="cacao",
            name="2026-05",
            start=date(2026, 5, 1),
            end=date(2026, 5, 31),
            status="abierto",
        )
        database.session.add(periodo)
        database.session.flush()
        database.session.add(
            RecurringJournalApplication(
                company="cacao",
                template_id=plantilla.id,
                fiscal_year="2026",
                accounting_period_id=periodo.id,
                accounting_period="2026-05",
                application_date=date(2026, 5, 31),
                status="reversed",
            )
        )
        database.session.commit()
        ids = {"user": user_id, "template": plantilla.id}
    yield application, ids
    with application.app_context():
        database.session.remove()
        database.engine.dispose()


def test_detalle_recurrente_muestra_etiquetas_no_codigos(escenario_recurrente):
    """El detalle no expone `approved` ni `reversed` como texto visible."""
    application, ids = escenario_recurrente
    client = application.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = ids["user"]
        session["_fresh"] = True

    response = client.get(f"/accounting/journal/recurring/{ids['template']}")

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "Approved" in html or "Aprobado" in html
    assert "Reversed" in html or "Revertida" in html
    assert ">reversed<" not in html


def test_frecuencia_recurrente_localiza_la_etiqueta():
    """La frecuencia usa el catálogo en inglés."""
    with force_locale("en"):
        assert recurring_frequency_label("monthly") == "Monthly"


def test_gettext_resuelve_etiquetas_del_cierre_en_ingles():
    """Las cadenas nuevas resuelven a inglés con el catálogo compilado."""
    with force_locale("en"):
        assert _("En progreso") == "In progress"
        assert _("Omitido") == "Skipped"
        assert _("Integridad contable") == "Ledger integrity"
