# Memoria y caché ante llamadas concurrentes de agentes

Refs: #2851

Se revisaron Cacao en `c4222937` y el [conector en d0a7466](https://github.com/cacao-accounting/cacao-accounting-conector/tree/d0a7466989ca2f75c1f870f41dfa0bf75147a151/plugins/cacao_mcp).
El conector apunta al submódulo de Cacao `3a67abc7`. Para medir el efecto de
estos cambios en el despliegue hay que probar la combinación de revisiones
que realmente se vaya a publicar.

## Qué multiplica el consumo

El adaptador llama a los manejadores de Cacao dentro de una transacción de
lectura. Una ráfaga de subagentes puede compartir el proceso y simultáneamente
mantener varias conexiones, conjuntos de resultados y respuestas en memoria.

- En `server.py` se limita la frecuencia por usuario. El valor predeterminado
  de 60 llamadas por minuto permite que varias lleguen juntas. El límite de
  1 MiB corresponde a la solicitud. La respuesta incluye el resultado como
  texto JSON y como `structuredContent`. El adaptador también recorre y copia
  el resultado en `_to_json_compatible`.
- `business_tools.py` calcula la antigüedad histórica y las retenciones
  mensuales antes de recortar la página. Pedir todas las páginas en paralelo
  puede repetir el informe completo para cada una.
- `betty_review.py` carga líneas y relaciones, construye una matriz con todas
  las columnas y la serializa para calcular `review_hash`. Es posible estudiar
  una serialización incremental verificando igualdad byte a byte del contenido
  firmado y conservando los bloqueos y la relectura al confirmar.
- El ensayo de `scripts/benchmark_mcp.py` ejercita `companies.list`. Sus tiempos
  no estiman los picos de revisión de borradores o informes extensos.

## Qué se puede reutilizar

Cacao conserva por proceso dos variantes parametrizadas del mayor y hasta
ocho de movimientos bancarios. Las claves solo indican qué filtros existen.
La comparación decimal incluye la expresión envuelta en la clave de compilación
de SQLAlchemy. Cada llamada vuelve a comprobar autorización y lee la base.

Para compartir resultados entre agentes se propone empezar por catálogos.
Una implementación en Redis necesita separar instalación, compañía, identidad,
alcance efectivo, herramienta, idioma, filtros y página. Los informes también
dependen de libro, moneda, corte y versión de los datos. Antes de reutilizar
una página hay que validar el acceso vigente. Una versión debe cambiar tras
cada escritura confirmada, incluidas las de Betty y las de la aplicación web.
Si la versión no es fiable o Redis falla, consultar la base. Un vencimiento
por sí solo deja una ventana de datos obsoletos.

Para una misma clave válida, una sola ejecución puede generar la respuesta
mientras las demás esperan con plazo acotado. Fijar límites de bytes por
entrada y de memoria total. Con claves distintas, controlar el número de
informes simultáneos por usuario, compañía y proceso antes de abrir la
transacción. Dimensionar con mediciones, reservando capacidad para la web.

La activación personal de Betty por compañía, las decisiones de autorización,
el estado del borrador y el hash de revisión requieren comprobación vigente.
Conservar la reserva transaccional de idempotencia de `betty_actions.py` y
la evidencia de auditoría de cada llamada.

## Validación de carga propuesta

En una base temporal representativa, repetir con 1, 4, 8 y 16 clientes, con
Redis disponible y desconectado. Combinar páginas idénticas y distintas de
mayor, bancos, antigüedad y revisión de borradores. Medir RSS máximo y tras
reposo, conexiones ocupadas, consultas SQL, bytes de respuesta, latencia p95
y tiempo de espera de una petición web en paralelo. Repetir con dos compañías,
revocar permisos entre llamadas y modificar un maestro mediante Betty.
Comprobar aislamiento, frescura, totales y ausencia de escrituras duplicadas.

## Mediciones locales de esta iteración

Con Python 3.14, SQLite temporal y cuatro hilos sincronizados, cada hilo
consultó la página completa de 500 movimientos de una misma cuenta. Se usó
un contexto Flask y una sesión por hilo, un proceso por variante, una ronda
de calentamiento y tres rondas medidas. Cada respuesta se verificó contra
las 500 referencias esperadas. Se cambió únicamente el manejador de banca
entre la versión base y la de trabajo.

| Pico de asignaciones de Python en bytes (`tracemalloc`) | Ronda 1 | Ronda 2 | Ronda 3 |
| --- | ---: | ---: | ---: |
| Manejador de banca de c4222937 | 6 656 927 | 6 778 791 | 6 856 977 |
| Proyección de columnas y consultas parametrizadas | 2 425 378 | 2 329 967 | 2 206 376 |

La mediana bajó un 65,6 %. Esta medición excluye el transporte MCP,
la serialización del conector y la memoria nativa de la base de datos.
No estima la capacidad de producción ni el ahorro de una caché de resultados.

En una ejecución independiente de arranque por modo, con `CACAO_TEST=1`
y SQLite en memoria, el RSS tras `create_app()` pasó de 178 500 a 169 216 KiB
en Cloud y de 178 560 a 168 880 KiB en Desktop. Se registraron 604 rutas
en los cuatro casos. Esta comparación corresponde a la carga diferida
inicial, previa a los cambios de consultas.
