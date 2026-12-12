# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Contrato de instantes UTC (#2599).

La base almacena instantes en UTC y la lectura devuelve siempre datetime
aware en UTC. Se rechaza un datetime naive de dominio, se convierte con
``astimezone`` (nunca reinterpretando la hora) y la fecha civil no se toca.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import Column, Integer, MetaData, Table, create_engine, select
from sqlalchemy.dialects import mysql, postgresql, sqlite
from sqlalchemy.engine import make_url

from cacao_accounting import create_app
from cacao_accounting.audit_chain import compute_payload_hash
from cacao_accounting.config import configuracion
from cacao_accounting.database import database
from cacao_accounting.database.utc import UTCDateTime, as_utc, ensure_utc, utcnow

UTC = timezone.utc
INSTANTE = datetime(2026, 11, 2, 5, 30, 0, 123456, tzinfo=UTC)


def test_utcnow_devuelve_instante_aware_con_microsegundos():
    """El reloj común entrega UTC aware y con precisión de microsegundos."""
    ahora = utcnow()
    assert ahora.tzinfo is timezone.utc
    assert ahora.microsecond >= 0


def test_as_utc_rechaza_datetime_naive():
    """Un datetime sin zona no es un instante inequívoco."""
    with pytest.raises(ValueError):
        as_utc(datetime(2026, 11, 2, 5, 30))


def test_as_utc_convierte_no_reinterpreta():
    """Un offset positivo se convierte al mismo instante en UTC."""
    manana = datetime(2026, 11, 2, 7, 30, tzinfo=timezone(timedelta(hours=2)))
    assert as_utc(manana) == INSTANTE.replace(microsecond=0)


def test_ensure_utc_repone_zona_solo_al_leer():
    """Un valor leído sin offset es UTC; uno con offset se normaliza."""
    assert ensure_utc(datetime(2026, 11, 2, 5, 30)) == datetime(2026, 11, 2, 5, 30, tzinfo=UTC)
    assert ensure_utc(datetime(2026, 11, 2, 0, 30, tzinfo=timezone(timedelta(hours=-5)))) == datetime(
        2026, 11, 2, 5, 30, tzinfo=UTC
    )
    assert ensure_utc(None) is None


@pytest.mark.parametrize("dialecto", [sqlite.dialect(), mysql.dialect(), postgresql.dialect()])
def test_bind_rechaza_naive_en_todos_los_motores(dialecto):
    """La validación de dominio es común, no depende del motor."""
    with pytest.raises(ValueError):
        UTCDateTime().process_bind_param(datetime(2026, 11, 2, 5, 30), dialecto)


@pytest.mark.parametrize("dialecto", [sqlite.dialect(), mysql.dialect()])
def test_bind_almacena_utc_sin_offset_en_sqlite_y_mysql(dialecto):
    """SQLite y MySQL guardan UTC sin offset; la zona se repone al leer."""
    valor = UTCDateTime().process_bind_param(INSTANTE, dialecto)
    assert valor == datetime(2026, 11, 2, 5, 30, 0, 123456)
    assert valor.tzinfo is None


def test_bind_conserva_timestamptz_en_postgresql():
    """PostgreSQL conserva el instante aware para TIMESTAMP WITH TIME ZONE."""
    valor = UTCDateTime().process_bind_param(INSTANTE, postgresql.dialect())
    assert valor.tzinfo is not None
    assert valor == INSTANTE


def test_mysql_usa_datetime_6():
    """MySQL no debe perder microsegundos por un fsp implícito de cero."""
    tipo = UTCDateTime().load_dialect_impl(mysql.dialect())
    assert tipo.__class__.__name__ == "DATETIME"
    assert tipo.fsp == 6


def test_result_acepta_texto_iso_de_escritores_externos():
    """Un texto ISO con o sin offset se resuelve como instante UTC."""
    tipo = UTCDateTime()
    assert tipo.process_result_value("2026-11-02 05:30:00.123456", None) == INSTANTE
    assert tipo.process_result_value("2026-11-01T23:30:00.123456-06:00", None) == INSTANTE
    assert tipo.process_result_value("2026-11-02T05:30:00.123456Z", None) == INSTANTE
    with pytest.raises(ValueError):
        tipo.process_result_value("no-es-un-instante", None)


def test_round_trip_sqlite_archivo_y_memoria(tmp_path):
    """El instante con microsegundos sobrevive en memoria y en archivo."""
    metadata = MetaData()
    tabla = Table(
        "utc_round_trip",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("ocurrio", UTCDateTime(), nullable=False),
    )
    valores = [INSTANTE, datetime(2026, 1, 1, 0, 0, 0, 1, tzinfo=timezone(timedelta(hours=-6)))]
    for url in ("sqlite://", f"sqlite:///{tmp_path / 'utc.sqlite'}"):
        engine = create_engine(url)
        metadata.create_all(engine)
        try:
            with engine.begin() as connection:
                connection.execute(
                    tabla.insert(), [{"id": index + 1, "ocurrio": valor} for index, valor in enumerate(valores)]
                )
            with engine.connect() as connection:
                leidos = connection.execute(select(tabla.c.ocurrio).order_by(tabla.c.id)).scalars().all()
            assert leidos == [valor.astimezone(UTC) for valor in valores]
            assert all(valor.tzinfo is not None for valor in leidos)
        finally:
            engine.dispose()


def test_hash_de_auditoria_estable_entre_naive_y_aware():
    """La canonicalización UTC del hash no cambia con el nuevo contrato."""
    base = {"id": "01", "document_type": "invoice", "timestamp": datetime(2026, 11, 2, 5, 30, 0, 123456)}
    aware = dict(base, timestamp=datetime(2026, 11, 2, 5, 30, 0, 123456, tzinfo=UTC))
    otra_zona = dict(base, timestamp=datetime(2026, 11, 1, 23, 30, 0, 123456, tzinfo=timezone(timedelta(hours=-6))))
    assert compute_payload_hash(base, version=2) == compute_payload_hash(aware, version=2)
    assert compute_payload_hash(aware, version=2) == compute_payload_hash(otra_zona, version=2)


@pytest.mark.database
def test_round_trip_en_el_motor_configurado():
    """El mismo contrato se cumple en el motor real de CI (SQLite/PG/MySQL)."""
    configured_uri = str(configuracion["SQLALCHEMY_DATABASE_URI"])
    expected_dialect = make_url(configured_uri).get_backend_name()
    app = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": configured_uri,
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "TESTING": True,
            "SECRET_KEY": "utc-contract-test",
        }
    )
    metadata = MetaData()
    tabla = Table(
        "utc_contract_probe",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("ocurrio", UTCDateTime(), nullable=False),
    )
    with app.app_context():
        engine = database.engine
        assert engine.dialect.name == expected_dialect
        metadata.drop_all(engine)
        metadata.create_all(engine)
        # Zona de sesión distinta de UTC: el instante devuelto no debe cambiar.
        session_zone = {
            "postgresql": "SET TIME ZONE 'America/Managua'",
            "mysql": "SET time_zone = '-06:00'",
        }.get(engine.dialect.name)
        try:
            with engine.begin() as connection:
                if session_zone:
                    connection.exec_driver_sql(session_zone)
                connection.execute(tabla.insert(), [{"id": 1, "ocurrio": INSTANTE}])
                leido = connection.execute(select(tabla.c.ocurrio)).scalar_one()
            assert leido == INSTANTE
            assert leido.tzinfo is not None
            # Un DST cercano tampoco desplaza el instante almacenado.
            con_dst = datetime(2026, 3, 8, 7, 30, tzinfo=UTC)
            with engine.begin() as connection:
                if session_zone:
                    connection.exec_driver_sql(session_zone)
                connection.execute(tabla.insert(), [{"id": 2, "ocurrio": con_dst}])
                leido_dst = connection.execute(select(tabla.c.ocurrio).where(tabla.c.id == 2)).scalar_one()
            assert leido_dst == con_dst
            # El hash de auditoría es igual antes y después de persistir.
            payload = {"id": "01", "document_type": "invoice", "timestamp": INSTANTE}
            payload_leido = {"id": "01", "document_type": "invoice", "timestamp": leido}
            assert compute_payload_hash(payload, version=2) == compute_payload_hash(payload_leido, version=2)
        finally:
            metadata.drop_all(engine)
            engine.dispose()
