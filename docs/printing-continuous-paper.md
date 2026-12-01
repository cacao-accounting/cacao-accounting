# Impresión en papel continuo

El servicio centralizado de impresión admite plantillas fijas y plantillas de
papel continuo. La selección depende únicamente de la plantilla elegida y
funciona para cualquier tipo documental registrado.

## Configuración

1. Cree o edite una plantilla en **Administración → Formatos de impresión**.
2. Desactive **Tamaño de papel fijo** para una plantilla continua.
3. Defina el ancho del papel en el CSS de la plantilla. No se agregan formatos
   ni anchos al modelo: una plantilla puede usar 58 mm u 80 mm.
4. Publique y seleccione la plantilla como predeterminada o elíjala
   explícitamente al imprimir.

Las plantillas fijas conservan `paper_size`, `orientation`, la validación PDF y
la exportación PDF. Las plantillas continuas se renderizan con el mismo Jinja2
y se entregan como HTML para `window.print()`; no se inyecta una regla
`@page size: letter/A4` y no se ofrece exportación PDF.

## Ejemplo reproducible para 58 mm

```html
<div class="ticket">
  <h1>{{ company.name }}</h1>
  <p>{{ title }}</p>
  <p>{{ doc.number }}</p>
  <table>
    {% for item in doc['items'] %}
    <tr>
      <td>{{ item.description }}</td>
      <td>{{ item.quantity }}</td>
      <td>{{ item.line_total }}</td>
    </tr>
    {% endfor %}
  </table>
  <p><strong>Total:</strong> {{ doc.grand_total }}</p>
</div>
```

```css
@page { margin: 0; }
body { margin: 0; color: #000; font-family: monospace; font-size: 12px; }
.ticket { width: 58mm; padding: 4mm; box-sizing: border-box; }
table { width: 100%; border-collapse: collapse; }
td { padding: 2px 0; vertical-align: top; }
```

Para 80 mm, cambie `.ticket { width: 58mm; }` por `width: 80mm` y ajuste el
padding si la impresora lo requiere. La altura es natural: el contenido puede
tener pocos o muchos renglones sin paginas fijas ni cortes introducidos por
Cacao.

## Impresión

Use **Imprimir** en la vista previa. El navegador abre su diálogo de impresión;
la barra de herramientas de Cacao se oculta al imprimir. El controlador de la
impresora térmica debe estar instalado y configurado en el sistema operativo
con el ancho de papel correcto.

Este flujo produce HTML/CSS convencional. No incluye ESC/POS, impresión raw,
comandos de corte, apertura de gaveta, acceso USB/serial/red, QZ Tray ni
silent printing. Cacao no promete control universal del hardware.
