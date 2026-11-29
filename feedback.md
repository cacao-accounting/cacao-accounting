# QA2 — bitácora de revisiones

Anclas: HEAD `515722500cb3fb0aa4fa3d9291862ce91473ba3b` para el primer lote y HEAD `e55fecf4a62be0dde14edf677944773a4d6598a7` para el lote #2400/#2398/#2395/#2392. Revisión estática independiente; no se ejecutaron pruebas ni linters. Ningún issue se cerró ni se hizo push.

- #2402 — revisados `b128d55f`, `c333c69c`: papel continuo conserva `is_fixed_size` por defecto, PDF controlado con 409 y validación no omisible; sin hallazgos, `fix-confirmed` → `fixed`.
- #2388 — revisado `8c794a64`: revalidación del fondo al entregar con rollback y acción oculta en lista; fallos de identidad multiempresa previos y ajenos; sin hallazgos, `fix-confirmed` → `fixed`.
- #2377 — revisado `2818ee4e`: duplicado independiente y msgid resuelto por `messages.mo` compilado en HEAD; rechazo QA3 cerrado, `fix-confirmed` → `fixed`.
- #2365 — revisado `2b0585b5`: `DocumentFlowError` capturado antes de `ValueError`, rollback y 409 para replay idéntico y modificado en AR/AP; sin hallazgos, `fix-confirmed` → `fixed`.
- #2131 — revisados `756a8cfc`, `760a0d51`, `8a8a0ca1`, `4fddfdc3`, `c333c69c`: guard de URL, token QR y unicidad global; mojibake y msgids resueltos, CSP/Alpine fuera de alcance; `fix-confirmed` → `fixed`.
- #1559 — revisados `436e7a48`, `3b6ffca8`, `e47f22ba`: KPI compara cantidades base recibidas y facturadas y conserva la orden mixta pendiente de facturar; sin hallazgos, `fix-confirmed` → `fixed`.
- #2364 — revisados `e95e6b4e`, `37ded0a3`: cancelación de lote por servicio real con SLE/SVL, reversas y valuación por libro; contrato intra-día documentado; sin hallazgos, `fix-confirmed` → `fixed`.
- #1802 — revisados `742d4138`, `25e73811`: devolución ligada a entrega valida contra `reversal_of` y regresión HTTP con stock/GL reales; sin hallazgos, `fix-confirmed` → `fixed`.
- #1592 — revisado `3b6ffca8`: orden mixta con stock completo y servicio sin facturar pasa a `pending_billing`; sin hallazgos, `fix-confirmed` → `fixed`.
- #1585 — revisados `052a6825`, `59c08a60`: aging AP/AR incluye devoluciones, conserva saldos negativos y aplica créditos una sola vez por servicio real; sin hallazgos, `fix-confirmed` → `fixed`.
- #1514 — revisado `071a0641`: cadena de zona horaria correcta, pero incorpora la migración incremental `20261128_0004_user_company_timezone.py` (`op.add_column`) prohibida por la política Pre-Alpha vigente; `fix-confirmed` → `needs-work` hasta retirarla y usar `create_all()`.
- #1496 — revisados `e17a2e63`, `55481950`: guarda de tercero en relaciones y en vínculo directo RFQ→cotización, con traducción resuelta; observación documental `#N8` no bloqueante, `fix-confirmed` → `fixed`.
- #1490 — revisado `371f5f18`: `update_budget()` persiste compañía, libro y año fiscal, conservando la guarda con líneas; sin hallazgos, `fix-confirmed` → `fixed`.
- #1487 — revisado `4f6338af`: las vistas pasan `budget.currency_id` al filtro y respetan monedas de tres decimales sin alterar valores; sin hallazgos, `fix-confirmed` → `fixed`.
- #2400 — revisado `eedc87f0`: extremos de período validados contra compañía y año fiscal, sin fallback al calendario completo y HTTP 400 controlado; sin hallazgos, `fix-confirmed` → `fixed`.
- #2398 — revisado `57451356`: la regresión compara la tupla completa de `DocumentRelation`, incluido `source_item_id`, tras el rechazo HTTP; sin hallazgos, `fix-confirmed` → `fixed`.
- #2395 — revisados `65d96c59`, `7f842cfc`: escenarios por compañía y captura de escrituras de `exchange_rate` sin borrados globales; sin hallazgos, `fix-confirmed` → `fixed`.
- #2392 — revisado `e816a83` sobre `31433bef`: recorte recalcula saldos y prorratea descuento/FX, con posting y conciliación AR/AP–GL reales; sin hallazgos, `fix-confirmed` → `fixed`.
- #2391 — revisado `5f5646e5`: relaciones usadas en reconstrucción exigen `created` previo al corte y conservan revertidas/canceladas después; sin hallazgos, `fix-confirmed` → `fixed`.
- #2384 — revisado `0465d4b8`: cuenta puente de landed cost debe existir, pertenecer a la compañía, estar activa/habilitada y ser hoja antes de persistir evidencia; sin hallazgos, `fix-confirmed` → `fixed`.
- #2383 — revisado `72d8cca0`: el árbol separa profundidad de ciclo y no propaga ciclo a ramas truncadas; siete escenarios cubiertos; sin hallazgos, `fix-confirmed` → `fixed`.
- #1955 — revisado `322f0455`: Kardex y bancos usan solo períodos completos y rechazan fechas manuales por URL con 400; sin hallazgos, `fix-confirmed` → `fixed`.
- #1837 — revisado `9a169812`: GL sin libro ni tercero entra a la matriz con claves vacías y `coalesce` de moneda; sin hallazgos, `fix-confirmed` → `fixed`.
- #1830 — revisado `fdbf53b5`: saldo histórico de vales usa entrega efectiva y fecha de liquidación/cancelación, no estado actual; sin hallazgos, `fix-confirmed` → `fixed`.
- #1812 — revisado `f779133b`: DN hija queda bloqueada por relación `invoice_delivery_note` mientras la factura esté activa y la cancelación arrastra solo su DN marcada; sin hallazgos, `fix-confirmed` → `fixed`.
- #1748 — revisado `f607f94f`: bandeja paginada con cachés por petición y consultas agrupadas; observación no bloqueante sobre paginación previa al filtro fino; `fix-confirmed` → `fixed`.
- #1589 — revisado `577fdc04`: apertura bancaria por moneda conservada al mezclar movimientos en otra divisa; sin hallazgos, `fix-confirmed` → `fixed`.
- #1552 — revisado `c8a3d289`: cierre de saldos valida flujo permitido, origen aprobado y línea perteneciente antes de persistir; sin hallazgos, `fix-confirmed` → `fixed`.
- #1570 — revisado `5097fd05`: notas de débito, crédito y devolución de ventas calculan estado por saldo pendiente; sin hallazgos, `fix-confirmed` → `fixed`.
- #1516 — revisado `bb7df787`: `journal_entry` se rechaza con 400 antes de insertar evidencia en el flujo genérico; sin hallazgos, `fix-confirmed` → `fixed`.
- #1513 — revisado `51572250`: previews fiscales tardías se descartan por `requestId`/firma y el envío se bloquea si la vista no es vigente; sin hallazgos, `fix-confirmed` → `fixed`.
- #1506 — revisados `cc6e3956`, `c05e1a08`: fechas con barras ambiguas se rechazan y las inequívocas se aceptan en el adaptador bancario; sin hallazgos, `fix-confirmed` → `fixed`.
- #1504 — revisado `51d45766`: la regla de auditoría corresponde al candidato con mayor score sobre el mismo destino, sin relajar la ambigüedad; sin hallazgos, `fix-confirmed` → `fixed`.
