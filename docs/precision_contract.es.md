# Contrato de precisión financiera

## Precisión y almacenamiento

La precisión final de cada importe la determina `Currency.decimals` de su
moneda destino. NIO y USD se contabilizan a dos decimales cuando así estén
configuradas. No se infiere precisión desde el texto del importe ni se aplica
una escala monetaria mínima global.

Las columnas monetarias permiten hasta ocho decimales (`Numeric(24, 8)`) para
preservar importes de monedas configuradas con hasta ocho decimales. Las
cantidades y los tipos de cambio conservan sus escalas específicas y no deben
confundirse con importes monetarios.

## Cálculo y cuantización

1. Mantener alta precisión decimal en conversiones, cálculos fiscales,
   valoraciones, costos unitarios y prorrateos intermedios.
2. Cuantizar el importe final al guardarlo o contabilizarlo, usando la moneda
   correspondiente al destino: documento, libro, cuenta bancaria o inventario.
3. En asientos Multi-Ledger, cuantizar cada importe final según la moneda de su
   libro. Validar que cada libro tenga débitos y créditos exactamente iguales.
4. Si esa cuantización genera un residuo legítimo, contabilizarlo en
   `CompanyDefaultAccount.default_rounding_account_id` dentro del mismo libro.
5. No generar ajustes por diferencias que desaparecen al cuantizar de forma
   correcta. Rechazar diferencias materiales o inconsistencias; la cuenta de
   redondeo no es un mecanismo para ocultarlas.
6. Mantener consistencia entre GL, AR/AP Ledger, Stock Ledger y los importes
   documentales, incluidas cancelaciones y reversiones append-only.

## Conversión y fronteras

- No convertir `Decimal` a `float` en cálculos financieros.
- Convertir las entradas con `Decimal(str(value))` y rechazar NaN e infinitos.
- Las tasas de cambio conservan precisión intermedia suficiente; cada
  conversión debe cuantizarse únicamente al destino monetario final.
- Las respuestas y formularios transmiten importes como cadenas decimales. La
  presentación puede formatear valores, pero no modifica el importe persistido.

## Verificación

Las regresiones deben cubrir monedas con cero, dos, tres y ocho decimales;
operaciones multilínea; residuos positivos y negativos; varios libros;
aplicación/cancelación y reversión. Cada ledger debe conservar balance exacto y
las diferencias con GL, AP/AR e inventario deben ser reconciliables.

Esta política fue aprobada el 2026-12-05 y está registrada en `SESSIONS.md`.

## Representación física y aritmética SQL

La capa central `cacao_accounting.database.decimal` implementa el contrato con
`ExactNumeric`, un `TypeDecorator` parametrizable por la precisión y escala de
cada columna:

- **SQLite:** el valor se persiste como `TEXT` canónico en notación fija, con la
  collation numérica `cacao_decimal`. No se usa la afinidad `NUMERIC` de SQLite,
  que convertiría importes fraccionarios a `REAL`. Cada conexión registra las
  funciones `decimal_add`, `decimal_sub`, `decimal_mul`, `decimal_neg` y
  `decimal_is_canonical`, y el agregado/ventana `decimal_sum`.
- **PostgreSQL y MySQL:** se conserva `NUMERIC`/`DECIMAL(precision, scale)` con
  lectura y escritura como `Decimal`.
- **Validación común:** los tres motores rechazan `NaN`, infinito, `float`,
  valores fuera de rango y valores con dígitos significativos fuera de la
  escala declarada. El adaptador nunca redondea ni trunca: si el servicio de
  dominio necesita reducir la escala, debe cuantizar antes con su política
  aprobada.

Los agregados exactos (`decimal_sum`) pueden superar el rango de una fila
individual. Los promedios no se calculan con `AVG` del motor: se obtienen de la
suma exacta y el conteo no nulo mediante `average_decimal()`, que divide en un
contexto decimal local explícito (28 dígitos, `ROUND_HALF_EVEN`) y produce el mismo
resultado en todos los motores.

### Acceso externo a bases SQLite

La representación `TEXT` es un detalle interno. Las herramientas SQLite
externas (CLI `sqlite3`, visores, exportadores, BI) no registran
automáticamente la collation ni las funciones decimales:

- Para comparar u ordenar numéricamente, deben registrar la collation
  `cacao_decimal` o convertir el texto con su propia capa decimal.
- `SUM()` nativo sobre esas columnas convierte a coma flotante y no es exacto;
  no debe usarse para totales financieros.
- Las copias de seguridad y restauración del archivo son seguras: el formato es
  texto y no depende de extensiones.
- Las consultas MCP, APIs, reportes y exportaciones de la aplicación sí conocen
  el contrato y devuelven `Decimal`; cualquier integración externa debe tratar
  estas columnas como texto decimal, nunca como número binario.
