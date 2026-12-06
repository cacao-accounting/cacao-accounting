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
