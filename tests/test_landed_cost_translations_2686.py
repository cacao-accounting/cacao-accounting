# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes
"""#2686: todas las cadenas visibles del flujo de costos de importación están en el catálogo inglés.

La revisión QA1 exigió que los mensajes agregados por el feature se traduzcan conforme a la
política multilingüe del proyecto. Esta prueba fija el inventario de msgids de #2686 y evita que
regresen al catálogo en inglés cadenas sin traducir.
"""

from pathlib import Path

import pytest
from babel.messages.pofile import read_po

CATALOGO_INGLES = Path(__file__).resolve().parents[1] / "cacao_accounting/translations/en/LC_MESSAGES/messages.po"

# Mensajes de validación del servicio y del motor de contabilización.
MENSAJES_SERVICIO = [
    "Cada artículo del expediente debe estar vinculado a su orden de compra.",
    "Cada cargo requiere un servicio de compra activo del catálogo.",
    "Cada línea de esta factura debe corresponder a un cargo único del proveedor.",
    "Cada línea de la factura debe corresponder a un cargo único del expediente.",
    "Cada línea debe estar vinculada al documento origen seleccionado.",
    "Cada línea del documento origen debe conservar su referencia.",
    "El cargo recibido no tiene una línea de recepción vinculada.",
    "El expediente aprobado de una orden debe ser la fuente de la recepción.",
    "El expediente de costos de importación indicado no existe.",
    "El expediente no pertenece a la orden de compra indicada.",
    "El cierre está obsoleto; prepárelo nuevamente con las facturas vigentes.",
    "El cierre está obsoleto; existe un cierre posterior contabilizado para el cargo.",
    "Anule primero el cierre de facturación del cargo antes de cancelar esta factura.",
    "El expediente no tiene todas sus líneas vinculadas a la orden de compra.",
    "El importe facturado debe ser mayor que cero.",
    "Factura de costos de importación creada correctamente.",
    "Falta la cuenta puente de costos de importación pendientes de facturar configurada para la compañía.",
    "La cantidad recibida excede la cantidad aprobada en el expediente.",
    "La corrección de costo no coincide con una recepción y bodega válidas.",
    "La corrección de costo no identifica una línea de recepción válida.",
    "La corrección de inventario disponible no coincide con existencias en bodega.",
    "La cuenta de costos de importación pendientes debe ser una cuenta puente activa y de detalle.",
    "La factura requiere una tasa de cambio positiva.",
    "La factura solo puede incluir cargos vigentes del proveedor seleccionado.",
    "La línea debe pertenecer al documento origen del expediente.",
    "La línea del expediente no está vinculada a la orden de compra.",
    "La moneda de la factura no existe o no está activa.",
    "La orden de compra debe estar aprobada para asociar costos de importación.",
    "La orden de compra no pertenece a la compañía indicada.",
    "La orden de compra seleccionada no existe.",
    "La recepción no coincide con el expediente aprobado de importación.",
    "La recepción requiere una tasa de cambio positiva.",
    "La recepción y el expediente deben compartir compañía, proveedor y moneda.",
    "La relación del expediente apunta a una línea ajena a la recepción.",
    "La reversa del ajuste requiere una moneda funcional configurada.",
    "Los cargos de una importación requieren proveedor y referencia de respaldo.",
    "Los cargos preasignados requieren una línea válida y un importe no negativo.",
    "No se pudo actualizar la valuación de inventario.",
    "No se puede reconstruir el prorrateo de la recepción.",
    "Proveedor, número de factura, fecha y moneda son obligatorios.",
    "Se requiere un expediente aprobado y vinculado a una orden para facturar los cargos.",
    "Se requiere un expediente aprobado y vinculado a una orden para facturar sus cargos.",
    "Seleccione al menos un cargo para esta factura.",
    "Solo un expediente de una orden aprobada puede generar una recepción.",
    "Todas las líneas de la recepción deben pertenecer al expediente.",
    "importe facturado",
]

# Etiquetas visibles de las plantillas del expediente y de la factura de cargos.
ETIQUETAS_PLANTILLA = [
    "Articulos de la Orden de Compra",
    "Cargos incluidos en esta factura",
    "Costos de importacion para documento:",
    "Crear factura",
    "Expediente:",
    "Factura de costos de importación",
    "Fecha de publicación",
    "Importe facturado",
    "Incluir",
    "Incluir cargo",
    "No hay cargos pendientes de facturar para este proveedor.",
    "Nueva factura de costos de importación",
    "Número de documento o referencia",
    "Proveedor del cargo",
    "Recepción vinculada al expediente de costos de importación:",
    "Referencia de respaldo",
    "Seleccione un servicio",
    "Servicio de compra",
]

# Acciones del registro de flujo documental, marcadas con la keyword _l().
ACCIONES_DOCUMENT_FLOW = [
    "Crear Expediente de Costos de Importación",
    "Crear Recepción de esta Importación",
    "Crear Factura de Costos de Importación",
]


def _catalogo():
    with CATALOGO_INGLES.open(encoding="utf-8") as archivo:
        return read_po(archivo)


@pytest.mark.parametrize("cadena", MENSAJES_SERVICIO + ETIQUETAS_PLANTILLA + ACCIONES_DOCUMENT_FLOW)
def test_cadena_de_2686_traducida_al_ingles(cadena):
    """Cada msgid visible de #2686 existe en el catálogo con una traducción no vacía."""
    catalogo = _catalogo()
    entrada = catalogo[cadena]
    assert entrada.string, f"cadena sin traducir en el catálogo inglés: {cadena}"


def test_terminologia_del_catalogo_en_2686():
    """Las cadenas centrales mantienen la terminología acordada del catálogo."""
    catalogo = _catalogo()
    assert catalogo["Expediente:"].string == "Shipment file:"
    assert catalogo["Referencia de respaldo"].string == "Supporting reference"
    assert catalogo["importe facturado"].string == "invoiced amount"
    assert (
        catalogo["La recepción y el expediente deben compartir compañía, proveedor y moneda."].string
        == "The receipt and the shipment file must share company, supplier and currency."
    )
