# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes
"""Tipos, expresiones y agregados decimales exactos.

SQLite no dispone de un tipo decimal nativo: la afinidad ``NUMERIC``
almacena enteros o coma flotante binaria y sus operadores aritméticos y
agregados convierten los operandos a ``REAL``. Cacao Accounting necesita que
los importes, cantidades y tasas financieras se conserven exactamente en los
tres motores soportados.

La estrategia central es:

* SQLite: almacenar el valor como texto decimal canónico con escala fija,
  comparar con la collation ``cacao_decimal`` y ejecutar aritmética/agregados
  mediante funciones de Python registradas en cada conexión.
* PostgreSQL y MySQL: conservar ``NUMERIC``/``DECIMAL`` nativos.

El código de negocio no distingue dialectos: usa :class:`ExactNumeric` en los
modelos y las expresiones :func:`decimal_sum`, :func:`decimal_sub`,
:func:`decimal_add`, :func:`decimal_mul` y :func:`decimal_neg` cuando necesita
aritmética exacta dentro de SQL. Los promedios se calculan en Python con
:func:`average_decimal` a partir de la suma exacta y el conteo no nulo.
"""

# ---------------------------------------------------------------------------------------
# Libreria estandar
# ---------------------------------------------------------------------------------------
from decimal import Context, Decimal, localcontext, ROUND_HALF_EVEN
from typing import Any, Optional

# ---------------------------------------------------------------------------------------
# Librerias de terceros
# ---------------------------------------------------------------------------------------
from sqlalchemy import CheckConstraint, Numeric, Table, Text, event, literal
from sqlalchemy.engine import Engine
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.sql.elements import BindParameter, Case, ClauseElement
from sqlalchemy.sql.expression import ColumnElement
from sqlalchemy.sql import operators
from sqlalchemy.sql.functions import FunctionElement, GenericFunction, coalesce
from sqlalchemy.sql.functions import sum as _sqlalchemy_sum
from sqlalchemy.types import TypeDecorator

DECIMAL_COLLATION = "cacao_decimal"

#: Operadores de comparación que deben usar la collation numérica exacta.
_NUMERIC_COMPARISON_OPERATORS = frozenset(
    {
        operators.eq,
        operators.ne,
        operators.lt,
        operators.le,
        operators.gt,
        operators.ge,
        operators.between_op,
    }
)

#: Precisión significativa usada al dividir (promedios). La división decimal
#: puede no ser terminante; el redondeo es explícito y no depende del contexto
#: global de ``decimal``.
DIVISION_PRECISION = 28
DIVISION_ROUNDING = ROUND_HALF_EVEN


def coerce_decimal(value: Any) -> Decimal:
    """Convierte entradas exactas admitidas a ``Decimal``.

    Se aceptan ``Decimal``, ``int`` y texto decimal. Se rechazan ``float``,
    ``bool`` y binarios: un valor binario ya perdió exactitud y no debe
    convertirse silenciosamente en un importe contable.
    """
    if isinstance(value, Decimal):
        decimal_value = value
    elif isinstance(value, bool):
        raise TypeError("Los valores booleanos no son importes decimales válidos.")
    elif isinstance(value, int):
        decimal_value = Decimal(value)
    elif isinstance(value, str):
        decimal_value = Decimal(value)
    elif isinstance(value, float):
        raise ValueError("No se admiten valores de coma flotante como importes decimales exactos.")
    else:
        raise TypeError(f"Tipo no admitido para un valor decimal: {type(value).__name__}")

    if not decimal_value.is_finite():
        raise ValueError("Los importes decimales deben ser finitos (sin NaN ni infinito).")
    return decimal_value


def _exponent(value: Decimal) -> int:
    """Devuelve el exponente entero de un decimal finito."""
    exponent = value.as_tuple().exponent
    if not isinstance(exponent, int):
        raise ValueError("Los importes decimales deben ser finitos.")
    return exponent


def _tuple_to_coefficient(value: Decimal) -> int:
    """Devuelve el coeficiente entero exacto de un ``Decimal``."""
    sign, digits, _ = value.as_tuple()
    coefficient = int("".join(str(digit) for digit in digits)) if digits else 0
    return -coefficient if sign else coefficient


def _from_coefficient_exponent(coefficient: int, exponent: int) -> Decimal:
    """Construye un ``Decimal`` exacto desde coeficiente y exponente.

    No utiliza el contexto aritmético global, por lo que no redondea sumas de
    magnitudes grandes ni acumulados que superan la precisión de una columna.
    """
    if coefficient == 0:
        return Decimal(0)
    sign = 1 if coefficient < 0 else 0
    digits = tuple(int(char) for char in str(abs(coefficient)))
    return Decimal((sign, digits, exponent))


def exact_add(left: Decimal, right: Decimal, *, subtract: bool = False) -> Decimal:
    """Suma (o resta) dos decimales alineando exponentes como enteros."""
    left_exponent = _exponent(left)
    right_exponent = _exponent(right)
    exponent = min(left_exponent, right_exponent)
    left_coefficient = _tuple_to_coefficient(left) * 10 ** (left_exponent - exponent)
    right_coefficient = _tuple_to_coefficient(right) * 10 ** (right_exponent - exponent)
    if subtract:
        right_coefficient = -right_coefficient
    return _from_coefficient_exponent(left_coefficient + right_coefficient, exponent)


def exact_multiply(left: Decimal, right: Decimal) -> Decimal:
    """Multiplica dos decimales usando coeficientes enteros exactos."""
    return _from_coefficient_exponent(
        _tuple_to_coefficient(left) * _tuple_to_coefficient(right),
        _exponent(left) + _exponent(right),
    )


def canonical_text(value: Decimal) -> str:
    """Representación textual canónica de un resultado exacto.

    Usa notación fija (sin exponentes) y normaliza el cero negativo. No impone
    la escala de una columna: los agregados pueden superar su rango.
    """
    if not value.is_finite():
        raise ValueError("Los importes decimales deben ser finitos.")
    if value == 0:
        return "0"
    return format(value, "f")


def validate_numeric_domain(value: Decimal, precision: Optional[int], scale: Optional[int]) -> None:
    """Valida escala representable y rango de ``Numeric(precision, scale)``.

    No redondea: un valor con dígitos significativos fuera de la escala se
    rechaza para que la pérdida de precisión nunca sea silenciosa. Los ceros
    de relleno más allá de la escala declarada sí se aceptan.
    """
    if scale is not None:
        exponent = _exponent(value)
        if exponent < -scale:
            discarded = value.as_tuple().digits[exponent + scale :]
            if any(discarded):
                raise ValueError(f"El valor {value} excede la escala {scale} y perdería precisión.")
    if precision is not None and scale is not None and value != 0:
        if value.adjusted() > precision - scale - 1:
            raise ValueError(f"El valor {value} excede el rango de Numeric({precision}, {scale}).")


def storage_text(value: Decimal, precision: Optional[int], scale: Optional[int]) -> str:
    """Valida y devuelve el texto canónico almacenado en SQLite.

    La escala declarada no se usa para redondear: un valor con dígitos
    significativos fuera de la escala se rechaza en lugar de truncarse. El
    rango se valida contra ``precision``/``scale`` de la columna.
    """
    validate_numeric_domain(value, precision, scale)
    if value == 0:
        value = abs(value)
    if scale is None:
        return canonical_text(value)
    return format(value, f".{scale}f")


def _decimal_collation(left: Any, right: Any) -> int:
    """Collation numérica para texto decimal canónico."""
    left_value = Decimal(str(left))
    right_value = Decimal(str(right))
    if left_value < right_value:
        return -1
    if left_value > right_value:
        return 1
    return 0


def _sqlite_add(left: Any, right: Any) -> Optional[str]:
    if left is None or right is None:
        return None
    return canonical_text(exact_add(coerce_decimal(left), coerce_decimal(right)))


def _sqlite_sub(left: Any, right: Any) -> Optional[str]:
    if left is None or right is None:
        return None
    return canonical_text(exact_add(coerce_decimal(left), coerce_decimal(right), subtract=True))


def _sqlite_mul(left: Any, right: Any) -> Optional[str]:
    if left is None or right is None:
        return None
    return canonical_text(exact_multiply(coerce_decimal(left), coerce_decimal(right)))


def _sqlite_neg(value: Any) -> Optional[str]:
    if value is None:
        return None
    negated = coerce_decimal(value).copy_negate()
    if negated == 0:
        negated = abs(negated)
    return canonical_text(negated)


def _sqlite_is_canonical(value: Any, precision: Any, scale: Any) -> int:
    """Valida que el texto almacenado sea la representación canónica exacta."""
    if value is None:
        return 1
    if not isinstance(value, str):
        return 0
    try:
        decimal_value = Decimal(value)
        expected = storage_text(
            decimal_value,
            int(precision) if precision is not None else None,
            int(scale) if scale is not None else None,
        )
    except (ValueError, TypeError, ArithmeticError):
        return 0
    return 1 if value == expected else 0


class _ExactAccumulator:
    """Acumulador decimal exacto con contexto local de precisión suficiente."""

    def __init__(self) -> None:
        self.accumulated = Decimal(0)
        self.context = Context(prec=DIVISION_PRECISION)
        self.count = 0

    def _accumulate(self, decimal_value: Decimal, *, subtract: bool = False) -> None:
        """Suma o resta sin redondear ampliando el contexto cuando hace falta."""
        exponent = min(_exponent(self.accumulated), _exponent(decimal_value))
        digits = max(self.accumulated.adjusted(), decimal_value.adjusted()) - exponent + 2
        if self.context.prec < digits:
            self.context.prec = digits
        if subtract:
            self.accumulated = self.context.subtract(self.accumulated, decimal_value)
        else:
            self.accumulated = self.context.add(self.accumulated, decimal_value)

    def step(self, value: Any) -> None:
        """Acumula un valor no nulo."""
        if value is None:
            return
        self._accumulate(coerce_decimal(value))
        self.count += 1

    def total(self) -> Optional[Decimal]:
        """Devuelve el total exacto o ``None`` si no se acumuló ningún valor."""
        return self.accumulated if self.count else None

    def remove(self, value: Any) -> None:
        """Descuenta un valor que sale del marco de la ventana."""
        if value is None:
            return
        self._accumulate(coerce_decimal(value), subtract=True)
        self.count -= 1


class _DecimalSum(_ExactAccumulator):
    """Agregado ``decimal_sum``: suma exacta; grupo vacío devuelve NULL."""

    def finalize(self) -> Optional[str]:
        total = self.total()
        return None if total is None else canonical_text(total)


class _DecimalWindowSum(_DecimalSum):
    """``decimal_sum`` como función de ventana exacta.

    SQLite solo permite funciones de ventana registradas explícitamente; el
    acumulador descuenta los valores que abandonan el marco mediante
    ``inverse`` conservando la aritmética decimal exacta.
    """

    def inverse(self, value: Any) -> None:
        """Descuenta un valor que deja de pertenecer a la ventana."""
        self.remove(value)

    def value(self) -> Optional[str]:
        """Devuelve el total exacto del marco actual de la ventana."""
        total = self.total()
        return None if total is None else canonical_text(total)


def average_decimal(total: Decimal, count: int) -> Decimal:
    """Calcula un promedio exacto a partir de la suma y el conteo no nulo.

    La división usa precisión y redondeo explícitos en un contexto local, de
    modo que el resultado es idéntico en todos los motores y no depende del
    contexto global de ``decimal``. No se usa ``AVG`` nativo.
    """
    if count <= 0:
        raise ValueError("El promedio decimal requiere al menos un valor.")
    with localcontext() as context:
        context.prec = DIVISION_PRECISION
        context.rounding = DIVISION_ROUNDING
        return total / Decimal(count)


def register_sqlite_decimal_connection(dbapi_connection: Any) -> None:
    """Registra collation, funciones y agregados exactos en una conexión SQLite."""
    dbapi_connection.create_collation(DECIMAL_COLLATION, _decimal_collation)
    dbapi_connection.create_function("decimal_add", 2, _sqlite_add, deterministic=True)
    dbapi_connection.create_function("decimal_sub", 2, _sqlite_sub, deterministic=True)
    dbapi_connection.create_function("decimal_mul", 2, _sqlite_mul, deterministic=True)
    dbapi_connection.create_function("decimal_neg", 1, _sqlite_neg, deterministic=True)
    dbapi_connection.create_function("decimal_is_canonical", 3, _sqlite_is_canonical, deterministic=True)
    dbapi_connection.create_window_function("decimal_sum", 1, _DecimalWindowSum)


@event.listens_for(Engine, "connect")
def _register_sqlite_decimal(dbapi_connection: Any, connection_record: Any) -> None:
    """Asegura las funciones decimales en toda conexión SQLite del proceso."""
    del connection_record
    if dbapi_connection.__class__.__module__ != "sqlite3":
        return
    register_sqlite_decimal_connection(dbapi_connection)


class ExactNumeric(TypeDecorator):
    """Tipo decimal exacto y portable para valores financieros.

    En SQLite el valor se persiste como ``TEXT`` canónico con la collation
    numérica ``cacao_decimal``; en PostgreSQL y MySQL se conserva
    ``NUMERIC(precision, scale)``. La escala de almacenamiento no es la
    precisión monetaria del libro: ``Currency.decimals`` sigue definiendo la
    cuantización del importe en su servicio de dominio.
    """

    impl = Numeric
    cache_ok = True

    class Comparator(Numeric.Comparator):
        """Comparador que compila aritmética decimal exacta por dialecto."""

        def __add__(self, other: Any) -> "decimal_add":
            """Compila la suma a una expresión decimal exacta."""
            return decimal_add(self.expr, decimal_clause(other))

        def __radd__(self, other: Any) -> "decimal_add":
            """Compila la suma con el operando decimal a la izquierda."""
            return decimal_add(decimal_clause(other), self.expr)

        def __sub__(self, other: Any) -> "decimal_sub":
            """Compila la resta a una expresión decimal exacta."""
            return decimal_sub(self.expr, decimal_clause(other))

        def __rsub__(self, other: Any) -> "decimal_sub":
            """Compila la resta con el operando decimal a la izquierda."""
            return decimal_sub(decimal_clause(other), self.expr)

        def __mul__(self, other: Any) -> "decimal_mul":
            """Compila la multiplicación a una expresión decimal exacta."""
            return decimal_mul(self.expr, decimal_clause(other))

        def __rmul__(self, other: Any) -> "decimal_mul":
            """Compila la multiplicación con el operando decimal a la izquierda."""
            return decimal_mul(decimal_clause(other), self.expr)

        def __neg__(self) -> "decimal_neg":
            """Compila la negación a una expresión decimal exacta."""
            return decimal_neg(self.expr)

        def __truediv__(self, other: Any) -> Any:
            """Rechaza la división SQL: no conserva la precisión decimal."""
            raise TypeError(
                "La división SQL de valores decimales no conserva la precisión; "
                "use average_decimal() o cuantice en el servicio de dominio."
            )

        def __rtruediv__(self, other: Any) -> Any:
            """Rechaza la división SQL con el valor decimal a la derecha."""
            raise TypeError(
                "La división SQL de valores decimales no conserva la precisión; "
                "use average_decimal() o cuantice en el servicio de dominio."
            )

    comparator_factory = Comparator

    def __init__(self, precision: Optional[int] = None, scale: Optional[int] = None, **kwargs: Any) -> None:
        """Conserva la precisión y escala declaradas para cada columna."""
        self.precision = precision
        self.scale = scale
        super().__init__(**kwargs)

    def load_dialect_impl(self, dialect: Any) -> Any:
        """Usa TEXT exacto en SQLite y NUMERIC nativo en el resto de motores."""
        if dialect.name == "sqlite":
            return dialect.type_descriptor(Text(collation=DECIMAL_COLLATION))
        return dialect.type_descriptor(Numeric(self.precision, self.scale, asdecimal=True))

    def process_bind_param(self, value: Any, dialect: Any) -> Any:
        """Valida y serializa el valor decimal al contrato del motor."""
        if value is None:
            return None
        decimal_value = coerce_decimal(value)
        validate_numeric_domain(decimal_value, self.precision, self.scale)
        if dialect.name == "sqlite":
            return storage_text(decimal_value, self.precision, self.scale)
        return decimal_value

    def process_result_value(self, value: Any, dialect: Any) -> Any:
        """Rechaza resultados aproximados y reconstruye el ``Decimal`` exacto."""
        if value is None:
            return None
        if dialect.name == "sqlite":
            if isinstance(value, float):
                raise ValueError("SQLite devolvió un valor de coma flotante para una columna decimal exacta.")
            return coerce_decimal(value if isinstance(value, str) else str(value))
        if isinstance(value, float):
            raise ValueError("El motor devolvió un valor de coma flotante para una columna decimal exacta.")
        return coerce_decimal(value)

    def process_literal_param(self, value: Any, dialect: Any) -> str:
        """Serializa literales con el mismo contrato canónico que las columnas."""
        del dialect
        decimal_value = coerce_decimal(value)
        return storage_text(decimal_value, self.precision, self.scale)


class DecimalExpression(TypeDecorator):
    """Tipo de resultado de expresiones decimales exactas.

    No representa una columna: procesa literales y resultados de funciones
    aritméticas/agregados. En SQLite los resultados viajan como texto exacto.
    """

    impl = Numeric
    cache_ok = True

    class Comparator(Numeric.Comparator):
        """Comparador que aplica la collation numérica solo a comparaciones."""

        def operate(self, op: Any, *other: Any, **kwargs: Any) -> Any:
            """Envuelve las comparaciones decimales sin afectar agregados ni ventanas."""
            if other and other[0] is not None and op in _NUMERIC_COMPARISON_OPERATORS:
                return op(
                    _NumericCollate(self.expr),
                    *(decimal_clause(value) for value in other),
                    **kwargs,
                )
            return super().operate(op, *other, **kwargs)

    comparator_factory = Comparator

    def load_dialect_impl(self, dialect: Any) -> Any:
        """Usa TEXT en SQLite y NUMERIC sin escala fija en el resto de motores."""
        if dialect.name == "sqlite":
            return dialect.type_descriptor(Text())
        return dialect.type_descriptor(Numeric(asdecimal=True))

    def process_bind_param(self, value: Any, dialect: Any) -> Any:
        """Serializa un literal decimal exacto sin imponer la escala de una columna."""
        if value is None:
            return None
        decimal_value = coerce_decimal(value)
        if dialect.name == "sqlite":
            return canonical_text(decimal_value)
        return decimal_value

    def process_result_value(self, value: Any, dialect: Any) -> Any:
        """Rechaza resultados aproximados de expresiones y agregados decimales."""
        if value is None:
            return None
        if dialect.name == "sqlite":
            if isinstance(value, float):
                raise ValueError("SQLite devolvió un valor de coma flotante en una expresión decimal exacta.")
            return coerce_decimal(value if isinstance(value, str) else str(value))
        if isinstance(value, float):
            raise ValueError("El motor devolvió un valor de coma flotante en una expresión decimal exacta.")
        return coerce_decimal(value)


def decimal_clause(value: Any) -> Any:
    """Convierte un valor Python u ORM en una cláusula SQL decimal tipada."""
    if isinstance(value, ClauseElement):
        return value
    as_clause = getattr(value, "__clause_element__", None)
    if callable(as_clause):
        return as_clause()
    return literal(coerce_decimal(value), type_=DecimalExpression())


class _DecimalFunction(FunctionElement):
    """Base de funciones aritméticas decimales exactas."""

    inherit_cache = True
    type = DecimalExpression()


class decimal_add(_DecimalFunction):
    """Suma exacta de dos operandos decimales."""

    inherit_cache = True
    name = "decimal_add"


class decimal_sub(_DecimalFunction):
    """Resta exacta de dos operandos decimales."""

    inherit_cache = True
    name = "decimal_sub"


class decimal_mul(_DecimalFunction):
    """Multiplicación exacta de dos operandos decimales."""

    inherit_cache = True
    name = "decimal_mul"


class decimal_neg(_DecimalFunction):
    """Negación exacta de un operando decimal."""

    inherit_cache = True
    name = "decimal_neg"


class decimal_sum(GenericFunction):
    """Suma decimal exacta; conserva la semántica NULL del ``SUM`` SQL."""

    inherit_cache = True
    type = DecimalExpression()


class _NumericCollate(ColumnElement):
    """Aplica la collation numérica de SQLite a una expresión decimal."""

    __visit_name__ = "numeric_collate"

    def __init__(self, expression: Any) -> None:
        """Conserva la expresión cuya comparación debe ser numérica."""
        self.wrapped_expression = expression


@compiles(_NumericCollate)
@compiles(_NumericCollate, "postgresql")
@compiles(_NumericCollate, "mysql")
def _compile_numeric_collate(element: _NumericCollate, compiler: Any, **keyword: Any) -> str:
    """Fuera de SQLite el tipo NUMERIC ya compara numéricamente."""
    return compiler.process(element.wrapped_expression, **keyword)


@compiles(_NumericCollate, "sqlite")
def _compile_numeric_collate_sqlite(element: _NumericCollate, compiler: Any, **keyword: Any) -> str:
    """Fuerza la collation numérica solo en la comparación, no en el agregado."""
    return f"{compiler.process(element.wrapped_expression, **keyword)} COLLATE {DECIMAL_COLLATION}"


@compiles(decimal_add)
@compiles(decimal_add, "postgresql")
@compiles(decimal_add, "mysql")
def _compile_decimal_add(element: FunctionElement, compiler: Any, **keyword: Any) -> str:
    left, right = list(element.clauses)
    return f"({compiler.process(left, **keyword)} + {compiler.process(right, **keyword)})"


@compiles(decimal_add, "sqlite")
def _compile_decimal_add_sqlite(element: FunctionElement, compiler: Any, **keyword: Any) -> str:
    return f"decimal_add({compiler.process(element.clauses, **keyword)})"


@compiles(decimal_sub)
@compiles(decimal_sub, "postgresql")
@compiles(decimal_sub, "mysql")
def _compile_decimal_sub(element: FunctionElement, compiler: Any, **keyword: Any) -> str:
    left, right = list(element.clauses)
    return f"({compiler.process(left, **keyword)} - {compiler.process(right, **keyword)})"


@compiles(decimal_sub, "sqlite")
def _compile_decimal_sub_sqlite(element: FunctionElement, compiler: Any, **keyword: Any) -> str:
    return f"decimal_sub({compiler.process(element.clauses, **keyword)})"


@compiles(decimal_mul)
@compiles(decimal_mul, "postgresql")
@compiles(decimal_mul, "mysql")
def _compile_decimal_mul(element: FunctionElement, compiler: Any, **keyword: Any) -> str:
    left, right = list(element.clauses)
    return f"({compiler.process(left, **keyword)} * {compiler.process(right, **keyword)})"


@compiles(decimal_mul, "sqlite")
def _compile_decimal_mul_sqlite(element: FunctionElement, compiler: Any, **keyword: Any) -> str:
    return f"decimal_mul({compiler.process(element.clauses, **keyword)})"


@compiles(decimal_neg)
@compiles(decimal_neg, "postgresql")
@compiles(decimal_neg, "mysql")
def _compile_decimal_neg(element: FunctionElement, compiler: Any, **keyword: Any) -> str:
    (operand,) = list(element.clauses)
    return f"(-{compiler.process(operand, **keyword)})"


@compiles(decimal_neg, "sqlite")
def _compile_decimal_neg_sqlite(element: FunctionElement, compiler: Any, **keyword: Any) -> str:
    return f"decimal_neg({compiler.process(element.clauses, **keyword)})"


@compiles(decimal_sum)
@compiles(decimal_sum, "postgresql")
@compiles(decimal_sum, "mysql")
def _compile_decimal_sum(element: FunctionElement, compiler: Any, **keyword: Any) -> str:
    return f"sum({compiler.process(element.clauses, **keyword)})"


@compiles(decimal_sum, "sqlite")
def _compile_decimal_sum_sqlite(element: FunctionElement, compiler: Any, **keyword: Any) -> str:
    return f"decimal_sum({compiler.process(element.clauses, **keyword)})"


def _argument_is_decimal(element: FunctionElement) -> bool:
    """Indica si el argumento de un agregado es decimal exacto."""
    clauses = list(element.clauses)
    if not clauses:
        return False
    argument_type = getattr(clauses[0], "type", None)
    return isinstance(argument_type, (ExactNumeric, DecimalExpression))


def _is_decimal_clause(clause: Any) -> bool:
    """Indica si la cláusula participa en el contrato decimal exacto."""
    return isinstance(getattr(clause, "type", None), (ExactNumeric, DecimalExpression))


def _render_decimal_literal(clause: Any, compiler: Any, **keyword: Any) -> str:
    """Compila un literal numérico como texto decimal cuando corresponde."""
    if isinstance(clause, BindParameter) and isinstance(clause.value, (int, Decimal)):
        return compiler.process(literal(Decimal(clause.value), type_=DecimalExpression()), **keyword)
    return compiler.process(clause, **keyword)


@compiles(Case, "sqlite")
def _compile_case_sqlite(element: Case, compiler: Any, **keyword: Any) -> str:
    """Compila ``CASE`` sin mezclar ramas decimales con literales numéricos.

    Una rama decimal devuelve texto; si otra rama es un literal numérico,
    SQLite lo entregaría como entero o ``REAL`` y el resultado perdería el
    contrato exacto.
    """
    result_clauses = [result for _, result in element.whens]
    if element.else_ is not None:
        result_clauses.append(element.else_)
    if not any(_is_decimal_clause(clause) for clause in result_clauses):
        return compiler.visit_case(element, **keyword)
    parts = ["CASE"]
    if element.value is not None:
        parts.append(compiler.process(element.value, **keyword))
    for condition, result in element.whens:
        parts.append(
            f"WHEN {compiler.process(condition, **keyword)} " f"THEN {_render_decimal_literal(result, compiler, **keyword)}"
        )
    if element.else_ is not None:
        parts.append(f"ELSE {_render_decimal_literal(element.else_, compiler, **keyword)}")
    parts.append("END")
    return " ".join(parts) + f" COLLATE {DECIMAL_COLLATION}"


@compiles(coalesce, "sqlite")
def _compile_coalesce_sqlite(element: FunctionElement, compiler: Any, **keyword: Any) -> str:
    """Compila ``coalesce`` sin mezclar texto decimal con literales numéricos.

    Si algún argumento es decimal exacto, los literales enteros o decimales se
    emiten como texto canónico. De lo contrario SQLite devolvería un valor
    numérico (``REAL``) para el resultado del ``coalesce`` y el adaptador
    rechazaría la lectura como pérdida de precisión.
    """
    clauses = list(element.clauses)
    if not any(_is_decimal_clause(clause) for clause in clauses):
        return compiler.visit_function(element, **keyword)
    parts = [_render_decimal_literal(clause, compiler, **keyword) for clause in clauses]
    return f"coalesce({', '.join(parts)}) COLLATE {DECIMAL_COLLATION}"


@compiles(_sqlalchemy_sum, "sqlite")
def _compile_sql_sum_sqlite(element: FunctionElement, compiler: Any, **keyword: Any) -> str:
    """Compila ``sum()`` a suma exacta solo cuando el argumento es decimal.

    Las sumas de enteros no financieros (conteos, versiones, filas) conservan
    el agregado nativo de SQLite.
    """
    arguments = compiler.process(element.clauses, **keyword)
    if _argument_is_decimal(element):
        return f"decimal_sum({arguments})"
    return f"sum({arguments})"


class CanonicalDecimalCheck(ColumnElement):
    """Cláusula CHECK que valida la representación textual canónica en SQLite."""

    __visit_name__ = "canonical_decimal_check"

    def __init__(self, column_name: str, precision: Optional[int], scale: Optional[int]) -> None:
        """Guarda la columna y su contrato para compilar el CHECK canónico."""
        self.column_name = column_name
        self.precision = precision
        self.scale = scale


@compiles(CanonicalDecimalCheck)
@compiles(CanonicalDecimalCheck, "postgresql")
@compiles(CanonicalDecimalCheck, "mysql")
def _compile_canonical_decimal_check(element: CanonicalDecimalCheck, compiler: Any, **keyword: Any) -> str:
    """Fuera de SQLite el tipo nativo ya garantiza el contrato de la columna."""
    del element, compiler, keyword
    return "1 = 1"


@compiles(CanonicalDecimalCheck, "sqlite")
def _compile_canonical_decimal_check_sqlite(element: CanonicalDecimalCheck, compiler: Any, **keyword: Any) -> str:
    del compiler, keyword
    column = element.column_name
    precision = "NULL" if element.precision is None else str(int(element.precision))
    scale = "NULL" if element.scale is None else str(int(element.scale))
    return f"({column} IS NULL OR decimal_is_canonical({column}, {precision}, {scale}) = 1)"


def _canonical_check_name(table_name: str, column_name: str) -> str:
    """Nombre estable y acotado para el CHECK canónico de una columna decimal."""
    import hashlib

    raw = f"ck_decimal_canonical_{table_name}_{column_name}"
    if len(raw) <= 64:
        return raw
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:10]
    return f"{raw[:53]}_{digest}"


_ADDED_CANONICAL_CHECKS = "cacao_decimal_canonical_checks"


@event.listens_for(Table, "before_create")
def _append_sqlite_canonical_checks(target: Table, connection: Any, **keyword: Any) -> None:
    """Agrega CHECKs de representación canónica solo al crear esquema SQLite.

    No se persisten en la metadata compartida: se retiran al terminar la
    creación para no incorporarlos al DDL de PostgreSQL o MySQL.
    """
    del keyword
    if connection.dialect.name != "sqlite":
        return
    added = []
    for column in target.columns:
        column_type = column.type
        if not isinstance(column_type, ExactNumeric):
            continue
        constraint = CheckConstraint(
            CanonicalDecimalCheck(column.name, column_type.precision, column_type.scale),
            name=_canonical_check_name(target.name, column.name),
        )
        target.append_constraint(constraint)
        added.append(constraint)
    target.info[_ADDED_CANONICAL_CHECKS] = added


@event.listens_for(Table, "after_create")
def _remove_sqlite_canonical_checks(target: Table, connection: Any, **keyword: Any) -> None:
    """Retira los CHECKs temporales de la metadata tras crear la tabla."""
    del connection, keyword
    for constraint in target.info.pop(_ADDED_CANONICAL_CHECKS, ()):
        target.constraints.discard(constraint)
