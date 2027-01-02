# Logo del sitio en formatos de impresión

Cacao Accounting expone el logo activo del sitio en las plantillas de impresión
mediante la variable `current_logo`. Esta es la forma soportada de incluir la
marca del negocio en facturas, comprobantes contables, pagos, certificados y
otros formatos de impresión.

## Qué contiene `current_logo`

`current_logo` se resuelve desde la configuración global de identidad del sitio:

- Si hay un logo del sitio configurado, `current_logo` apunta a
  `/site-logo/<filename>`.
- Si no hay logo configurado, `current_logo` usa el respaldo de branding de
  Cacao Accounting, por ejemplo `/static/media/brand.svg`.

El valor es una URL pública absoluta cuando hay contexto de petición disponible
o cuando está configurada `PUBLIC_BASE_URL`. En renderizados de muestra sin
petición se usa un fallback determinista para que las plantillas puedan
validarse.

## Incluir el logo en una plantilla de impresión

Use `current_logo` como una URL normal de imagen:

```jinja
{% if current_logo is defined and current_logo %}
  <img src="{{ current_logo }}" alt="Logo" class="company-logo">
{% endif %}
```

Un encabezado típico de empresa para facturas o certificados puede usarlo así:

```jinja
<div class="print-header">
  <div class="company-info">
    {% if current_logo is defined and current_logo %}
      <img src="{{ current_logo }}" alt="Logo" class="company-logo">
    {% endif %}
    <h1>{{ company.name }}</h1>
    <div>{{ company.tax_id }}</div>
    <div>{{ company.address }}</div>
  </div>
</div>
```

Las plantillas de sistema predeterminadas para factura y diario incluyen este
bloque. Las plantillas personalizadas existentes no se sobrescriben de forma
automática; si un certificado o factura personalizada debe mostrar el logo,
agregue el mismo bloque con `current_logo` a esa plantilla.

## Medios soportados para el logo del sitio

El logo configurable del sitio acepta imágenes rasterizadas:

- PNG
- JPG
- WEBP

El logo configurado se almacena en la carpeta de branding de la instancia y se
referencia con un nombre derivado del contenido. La ruta pública solo sirve el
archivo exacto del logo activo.

## Certificados y otros documentos imprimibles

La misma variable `current_logo` está disponible para todos los documentos
imprimibles construidos con el contexto común de impresión, incluyendo:

- facturas de venta;
- facturas de compra;
- certificados de retención;
- comprobantes de pago;
- asientos contables;
- otros formatos registrados de impresión.

Para plantillas de certificados, coloque el logo dentro del encabezado o del
bloque de empresa, por ejemplo:

```jinja
<div class="company-info">
  {% if current_logo is defined and current_logo %}
    <img src="{{ current_logo }}" alt="Logo" class="company-logo">
  {% endif %}
  <h1>{{ company.name }}</h1>
</div>
```

## Renderizado PDF y seguridad

El renderizador de PDF no abre solicitudes HTTP genéricas ni acepta rutas
locales arbitrarias provenientes de plantillas. La aplicación deriva una
allowlist pequeña del logo activo y la pasa al trabajador de PDF. Eso permite
resolver el logo localmente mientras se conserva el aislamiento SSRF del render
de impresión.

Por tanto, los medios permitidos en impresión son:

- URIs `data:` generadas por la aplicación, como imágenes QR de validación;
- recursos públicos de la aplicación bajo `/static/`;
- el logo activo exacto servido desde `/site-logo/<filename>`.

No use rutas locales arbitrarias, URLs externas de imágenes ni SVG en línea
provisto por el usuario en las plantillas de impresión.
