# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Contrato del tipo decimal exacto y de las expresiones SQL portables (#2596)."""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_EVEN, localcontext

import pytest
from sqlalchemy import Column, Integer, MetaData, Table, create_engine, func, inspect, literal, select, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError, StatementError
from sqlalchemy.orm import Session, registry

from cacao_accounting.database.decimal import (
    DECIMAL_COLLATION,
    DecimalExpression,
    ExactNumeric,
    average_decimal,
    decimal_neg,
)

metadata = MetaData()

ledger = Table(
    "decimal_ledger",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("amount", ExactNumeric(24, 8), nullable=False),
    Column("qty", ExactNumeric(20, 9)),
    Column("fee", ExactNumeric(24, 8), default=Decimal("0.01"), nullable=True),
)

orm_registry = registry()


class LedgerRow:
    """Mapeo ORM de prueba para validar bind y result del tipo decimal."""


orm_registry.map_imperatively(LedgerRow, ledger)


@pytest.fixture
def motor():
    """Motor SQLite en memoria con el esquema decimal creado desde los modelos."""
    engine = create_engine("sqlite://")
    metadata.create_all(engine)
    try:
        yield engine
    finally:
        engine.dispose()


def _insertar(engine, filas):
    with engine.begin() as connection:
        connection.execute(ledger.insert(), filas)


def _importe(engine, column=None):
    column = column if column is not None else ledger.c.amount
    with engine.connect() as connection:
        return connection.execute(select(func.sum(column))).scalar_one()


def test_round_trip_exacto_de_valores_monetarios(motor):
    """Las cuatro cifras de evidencia sobreviven sin pérdida en SQLite."""
    valores = [
        Decimal("123456789012345.12345678"),
        Decimal("12345678901.12345678"),
        Decimal("9999999999999999.99999999"),
        Decimal("123456789.12345678"),
    ]
    _insertar(motor, [{"id": index + 1, "amount": valor} for index, valor in enumerate(valores)])
    with motor.connect() as connection:
        leidos = connection.execute(select(ledger.c.amount).order_by(ledger.c.id)).scalars().all()
        tipos = connection.execute(text("SELECT typeof(amount) FROM decimal_ledger")).scalars().all()
    assert leidos == valores
    assert set(tipos) == {"text"}


def test_escala_declarada_conserva_ceros_de_relleno(motor):
    """Un valor numéricamente representable no se rechaza por ceros sobrantes."""
    _insertar(motor, [{"id": 1, "amount": Decimal("36.500000000")}])
    with motor.connect() as connection:
        almacenado = connection.execute(text("SELECT amount FROM decimal_ledger")).scalar_one()
        leido = connection.execute(select(ledger.c.amount)).scalar_one()
    assert almacenado == "36.50000000"
    assert leido == Decimal("36.5")


@pytest.mark.parametrize(
    "valor",
    [
        Decimal("1.000000001"),
        Decimal("10000000000000000.00000000"),
        Decimal("NaN"),
        Decimal("Infinity"),
    ],
)
def test_rechaza_valores_fuera_de_contrato(motor, valor):
    """Los valores con escala o rango excesivo, NaN e infinito no se persisten."""
    with pytest.raises((ValueError, IntegrityError, StatementError)):
        _insertar(motor, [{"id": 1, "amount": valor}])


def test_rechaza_float_y_texto_invalido_en_la_frontera(motor):
    """La frontera decimal no convierte floats ni acepta texto arbitrario."""
    with pytest.raises(StatementError):
        _insertar(motor, [{"id": 1, "amount": 1.5}])
    with pytest.raises(StatementError):
        _insertar(motor, [{"id": 2, "amount": "no-es-un-decimal"}])


def test_check_de_sqlite_bloquea_escrituras_no_canonicas(motor):
    """Un bypass del ORM no puede degradar el texto almacenado."""
    with pytest.raises(IntegrityError):
        with motor.begin() as connection:
            connection.exec_driver_sql("INSERT INTO decimal_ledger (id, amount) VALUES (1, '12.5')")


def test_suma_exacta_sobrevive_a_grandes_magnitudes(motor):
    """La suma exacta no depende del REAL de SQLite."""
    _insertar(
        motor,
        [
            {"id": 1, "amount": Decimal("9999999999999999.99999999")},
            {"id": 2, "amount": Decimal("0.00000001")},
            {"id": 3, "amount": Decimal("2.00000000")},
            {"id": 4, "amount": Decimal("10.00000000")},
            {"id": 5, "amount": Decimal("0.00000000")},
        ],
    )
    assert _importe(motor) == Decimal("10000000000000012.00000000")


def test_suma_supera_el_rango_de_un_entero_de_64_bits(motor):
    """El agregado exacto no se limita al rango de un INTEGER de SQLite."""
    valor = Decimal("9999999999999999.99999999")
    _insertar(motor, [{"id": index + 1, "amount": valor} for index in range(1000)])
    total = _importe(motor)
    assert total == valor * 1000
    assert total > Decimal(2**63)


def test_suma_de_grupo_vacio_conserva_null(motor):
    """SUM sin filas devuelve NULL, como el agregado nativo."""
    assert _importe(motor) is None


def test_suma_de_ventana_calcula_saldo_acumulado_exacto(motor):
    """La ventana acumulada usa aritmética decimal exacta y respeta el orden."""
    _insertar(
        motor,
        [
            {"id": 1, "amount": Decimal("0.00000001")},
            {"id": 2, "amount": Decimal("9999999999999999.99999999")},
            {"id": 3, "amount": Decimal("2.00000000")},
        ],
    )
    acumulado = func.sum(ledger.c.amount).over(order_by=ledger.c.id)
    with motor.connect() as connection:
        saldos = connection.execute(select(acumulado).order_by(ledger.c.id)).scalars().all()
    assert saldos == [
        Decimal("0.00000001"),
        Decimal("10000000000000000.00000000"),
        Decimal("10000000000000002.00000000"),
    ]


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("10", "2"),
        ("-10", "-2"),
        ("0.00000000", "-0.00000000"),
        ("1.0", "1.00000000"),
        ("0.00000001", "0"),
        ("9999999999999999.99999999", "10000000000000000"),
        ("-0.5", "0.5"),
        ("-2.00000000", "-10.00000000"),
    ],
)
def test_collation_numerica_coincide_con_decimal(left, right):
    """La collation rápida mantiene el mismo orden que la comparación Decimal."""
    from cacao_accounting.database.decimal import _decimal_collation

    esperado = (Decimal(left) > Decimal(right)) - (Decimal(left) < Decimal(right))
    assert _decimal_collation(left, right) == esperado


def test_orden_numerico_con_collation_incluye_negativos(motor):
    """ORDER BY compara numéricamente y no lexicográficamente."""
    valores = ["-10", "-2", "0", "2", "10"]
    _insertar(motor, [{"id": index + 1, "amount": Decimal(valor)} for index, valor in enumerate(valores)])
    with motor.connect() as connection:
        ordenados = connection.execute(select(ledger.c.amount).order_by(ledger.c.amount)).scalars().all()
    assert ordenados == [Decimal(valor) for valor in valores]


def test_expresiones_aritmeticas_decimales_son_exactas(motor):
    """Las expresiones del comparador usan las funciones decimales registradas."""
    _insertar(motor, [{"id": 1, "amount": Decimal("9999999999999999.99999999"), "qty": Decimal("0.00000001")}])
    expresion = select(
        ledger.c.amount + ledger.c.qty,
        ledger.c.amount - ledger.c.qty,
        ledger.c.amount * Decimal("2"),
        -ledger.c.qty,
    )
    with motor.connect() as connection:
        resultado = connection.execute(expresion).one()
    assert resultado[0] == Decimal("10000000000000000.00000000")
    assert resultado[1] == Decimal("9999999999999999.99999998")
    assert resultado[2] == Decimal("19999999999999999.99999998")
    assert resultado[3] == Decimal("-0.00000001")


def test_division_sql_de_decimales_se_rechaza(motor):
    """La división nativa en SQL se rechaza para no reintroducir REAL."""
    del motor
    with pytest.raises(TypeError):
        ledger.c.amount / 2
    with pytest.raises(TypeError):
        2 / ledger.c.amount


def test_comparaciones_in_between_y_having_son_numericas(motor):
    """IN, BETWEEN y HAVING comparan por valor decimal, no lexicográficamente."""
    _insertar(
        motor,
        [
            {"id": 1, "amount": Decimal("-10"), "qty": Decimal("1")},
            {"id": 2, "amount": Decimal("2"), "qty": Decimal("1")},
            {"id": 3, "amount": Decimal("10"), "qty": Decimal("2")},
        ],
    )
    with motor.connect() as connection:
        en_lista = (
            connection.execute(select(ledger.c.amount).where(ledger.c.amount.in_([Decimal("-10"), Decimal("10")])))
            .scalars()
            .all()
        )
        entre = (
            connection.execute(select(ledger.c.amount).where(ledger.c.amount.between(Decimal("-1"), Decimal("9"))))
            .scalars()
            .all()
        )
        having = connection.execute(
            select(ledger.c.qty, func.sum(ledger.c.amount))
            .group_by(ledger.c.qty)
            .having(func.sum(ledger.c.amount) > Decimal("0"))
        ).all()
    assert sorted(en_lista) == [Decimal("-10"), Decimal("10")]
    assert entre == [Decimal("2")]
    assert having == [(Decimal("2"), Decimal("10.00000000"))]


def test_composicion_case_join_cte_y_update(motor):
    """CASE, COALESCE, MIN/MAX, JOIN, CTE y UPDATE conservan el texto exacto."""
    from sqlalchemy import case, update

    _insertar(
        motor,
        [
            {"id": 1, "amount": Decimal("-2"), "qty": Decimal("1")},
            {"id": 2, "amount": Decimal("10"), "qty": Decimal("1")},
        ],
    )
    with motor.begin() as connection:
        connection.execute(
            update(ledger)
            .where(ledger.c.id == 1)
            .values(amount=ledger.c.amount + Decimal("1"), qty=ledger.c.qty * Decimal("2"))
        )
    with motor.connect() as connection:
        actualizado = connection.execute(select(ledger.c.amount, ledger.c.qty).where(ledger.c.id == 1)).one()
        filas = connection.execute(
            select(
                case((ledger.c.amount > 0, ledger.c.amount), else_=Decimal("0")),
                func.coalesce(ledger.c.amount, Decimal("0")),
            ).order_by(ledger.c.id)
        ).all()
        agregados = connection.execute(select(func.min(ledger.c.amount), func.max(ledger.c.amount))).one()
        comparacion = connection.execute(
            select(case((ledger.c.id == 1, ledger.c.amount), else_=Decimal("0")) == Decimal("0")).where(ledger.c.id == 2)
        ).scalar_one()
        cte = select(ledger.c.amount).where(ledger.c.amount > 0).cte("positivos")
        desde_cte = connection.execute(select(cte.c.amount)).scalars().all()
        por_valor = (
            connection.execute(
                select(ledger.c.id).select_from(
                    ledger.join(ledger.alias("otra"), ledger.c.amount == ledger.alias("otra").c.amount)
                )
            )
            .scalars()
            .all()
        )
    assert actualizado == (Decimal("-1.00000000"), Decimal("2.000000000"))
    assert filas == [(Decimal("0"), Decimal("-1.00000000")), (Decimal("10.00000000"), Decimal("10.00000000"))]
    assert agregados == (Decimal("-1.00000000"), Decimal("10.00000000"))
    assert comparacion is True
    assert desde_cte == [Decimal("10.00000000")]
    assert sorted(por_valor) == [1, 2]


def test_persistencia_orm_aplica_defaults_decimales(motor):
    """El ORM conserva Decimal en bind/result y procesa defaults de columna."""
    with Session(motor) as session:
        session.add(LedgerRow(amount=Decimal("1.23456789"), qty=Decimal("0.000000001")))
        session.commit()
    with Session(motor) as session:
        fila = session.scalars(select(LedgerRow)).one()
        assert fila.amount == Decimal("1.23456789")
        assert fila.qty == Decimal("0.000000001")
        assert fila.fee == Decimal("0.01")
        assert isinstance(fila.amount, Decimal)


def test_no_hay_tipos_numericos_aproximados_en_los_modelos():
    """Guarda de regresión: ningún modelo financiero vuelve a Numeric/Float."""
    from sqlalchemy import Numeric

    from cacao_accounting.database import database

    aproximados = []
    for table in database.metadata.tables.values():
        for column in table.columns:
            if isinstance(column.type, ExactNumeric):
                continue
            if isinstance(column.type, Numeric) or column.type.__class__.__name__.upper() in {"FLOAT", "REAL", "DOUBLE"}:
                aproximados.append(f"{table.name}.{column.name}")
    assert aproximados == []


def test_funciones_y_collation_en_cada_conexion_sqlite(tmp_path):
    """Cada conexión del pool, y las de archivo, registran funciones y collation."""
    engine = create_engine(f"sqlite:///{(tmp_path / 'exacto.sqlite').as_posix()}", pool_size=2, max_overflow=0)
    metadata.create_all(engine)
    try:
        with engine.begin() as connection:
            connection.execute(
                ledger.insert(),
                [
                    {"id": 1, "amount": Decimal("9999999999999999.99999999")},
                    {"id": 2, "amount": Decimal("0.00000001")},
                    {"id": 3, "amount": Decimal("-2.00000000")},
                ],
            )
        with engine.connect() as primera, engine.connect() as segunda:
            for connection in (primera, segunda):
                assert connection.execute(select(func.sum(ledger.c.amount))).scalar_one() == Decimal(
                    "9999999999999998.00000000"
                )
                ordenados = connection.execute(select(ledger.c.amount).order_by(ledger.c.amount)).scalars().all()
                assert ordenados == [Decimal("-2"), Decimal("0.00000001"), Decimal("9999999999999999.99999999")]
    finally:
        engine.dispose()


def test_negacion_conserva_mas_de_28_digitos(motor):
    """La negación no depende del contexto decimal global."""
    valor = Decimal("123456789012345678901234567890.12345678")
    with localcontext() as contexto:
        contexto.prec = 6
        with motor.connect() as connection:
            negado = connection.execute(select(decimal_neg(literal(valor, type_=DecimalExpression())))).scalar_one()
            cero = connection.execute(
                select(decimal_neg(literal(Decimal("0.00000000"), type_=DecimalExpression())))
            ).scalar_one()
    assert negado == Decimal("-123456789012345678901234567890.12345678")
    assert str(negado) == "-123456789012345678901234567890.12345678"
    assert cero == 0
    assert str(cero) == "0"


def test_compilacion_postgresql_conserva_numeric_nativo(motor):
    """PostgreSQL conserva NUMERIC/DECIMAL y los operadores nativos."""
    del motor
    from sqlalchemy.schema import CreateTable

    for dialecto in (postgresql.dialect(),):
        ddl = str(CreateTable(ledger).compile(dialect=dialecto))
        assert "NUMERIC(24, 8)" in ddl.upper() or "DECIMAL(24, 8)" in ddl.upper()
        consulta = str(select(func.sum(ledger.c.amount)).compile(dialect=dialecto))
        assert "decimal_sum" not in consulta
        assert "sum(decimal_ledger.amount)" in consulta


def test_validacion_de_escala_tambien_aplica_en_motores_cloud(motor):
    """PostgreSQL rechaza valores fuera de escala antes de escribir."""
    del motor
    for dialecto in (postgresql.dialect(),):
        tipo = ExactNumeric(24, 8)
        with pytest.raises(ValueError):
            tipo.process_bind_param(Decimal("1.000000001"), dialecto)
        assert tipo.process_bind_param(Decimal("1.00000000"), dialecto) == Decimal("1.00000000")


def test_promedio_usa_contexto_explicito_y_no_el_global(motor):
    """El promedio es reproducible sin depender del contexto decimal global."""
    del motor
    with localcontext() as contexto:
        contexto.prec = 4
        contexto.rounding = ROUND_HALF_EVEN
        resultado = average_decimal(Decimal("100"), 3)
    assert resultado == Decimal("33.33333333333333333333333333")
    with pytest.raises(ValueError):
        average_decimal(Decimal("1"), 0)


def test_esquema_fisico_sqlite_usa_texto_con_collation(motor):
    """La columna decimal de SQLite es TEXT con collation numérica."""
    columnas = {columna["name"]: columna["type"] for columna in inspect(motor).get_columns("decimal_ledger")}
    assert columnas["amount"].__class__.__name__ == "TEXT"
    from sqlalchemy.dialects import sqlite
    from sqlalchemy.schema import CreateTable

    ddl = str(CreateTable(ledger).compile(dialect=sqlite.dialect()))
    assert "COLLATE" in ddl and DECIMAL_COLLATION in ddl
    assert ledger.c.amount.type.load_dialect_impl(sqlite.dialect()).collation == DECIMAL_COLLATION


@pytest.mark.database
def test_agregados_exactos_en_el_motor_configurado():
    """El mismo contrato decimal se cumple en SQLite/PostgreSQL reales.

    Verifica suma exacta con cancelacion de magnitudes, agregado superior al
    rango de una fila y promedio calculado en Python desde la suma exacta con
    una politica de division explicita e identica en los tres motores.
    """
    from sqlalchemy.engine import make_url

    from cacao_accounting import create_app
    from cacao_accounting.config import configuracion
    from cacao_accounting.database import database
    from cacao_accounting.database.decimal import average_decimal

    configured_uri = str(configuracion["SQLALCHEMY_DATABASE_URI"])
    expected_dialect = make_url(configured_uri).get_backend_name()
    app = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": configured_uri,
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "TESTING": True,
            "SECRET_KEY": "decimal-engine-contract",
        }
    )
    valores = [
        Decimal("9999999999999999.99999999"),
        Decimal("-9999999999999999.99999998"),
        Decimal("0.00000001"),
        Decimal("-2.50000000"),
        Decimal("10.12345678"),
    ]
    with app.app_context():
        engine = database.engine
        assert engine.dialect.name == expected_dialect
        metadata.drop_all(engine)
        metadata.create_all(engine)
        try:
            _insertar(engine, [{"id": index + 1, "amount": valor} for index, valor in enumerate(valores)])
            esperado = sum(valores, Decimal("0"))
            assert _importe(engine) == esperado
            # Suma independiente: 7.62345680; el promedio de 5 es exacto.
            assert esperado == Decimal("7.62345680")
            promedio = average_decimal(esperado, len(valores))
            assert promedio == Decimal("1.52469136")
            # Division no terminante: politica explicita de 28 digitos.
            assert average_decimal(Decimal("1"), 3) == Decimal("0.3333333333333333333333333333")
            with engine.connect() as connection:
                negado = connection.execute(select(func.sum(decimal_neg(ledger.c.amount)))).scalar_one()
            assert negado == -esperado
        finally:
            metadata.drop_all(engine)
            engine.dispose()


def test_el_esquema_de_pruebas_incluye_los_check_canonicos(app):
    """El esquema que usa la suite no omite la defensa canónica de SQLite."""
    from cacao_accounting.database import database

    with app.app_context():
        ddl = database.session.execute(
            database.select(database.text("sql"))
            .select_from(database.text("sqlite_master"))
            .where(database.text("name = 'gl_entry'"))
        ).scalar_one()
    assert "decimal_is_canonical" in ddl


def test_cache_compilada_distingue_agregados_y_reenlaza_importes(motor):
    """El SQL de HAVING se reutiliza sin congelar el umbral ni confundir importe y comisión."""
    _insertar(motor, [{"amount": Decimal("10.00000001"), "fee": Decimal("0.25")}])
    cache = {}
    with motor.connect().execution_options(compiled_cache=cache) as connection:

        def matches(column, threshold):
            """Consulta el mismo grupo variando la expresión y el umbral."""
            statement = select(ledger.c.id).group_by(ledger.c.id).having(func.sum(column) > Decimal(threshold))
            return connection.scalars(statement).all()

        assert matches(ledger.c.amount, "10") == [1]
        assert len(cache) == 1
        assert matches(ledger.c.amount, "10.00000001") == []
        assert len(cache) == 1
        assert matches(ledger.c.fee, "10") == []
        assert matches(ledger.c.fee, "0.24") == [1]
        assert len(cache) == 2
