# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes
"""Excepciones para el servicio de impresión."""


class PrintingError(Exception):
    """Base exception for printing service."""

    _safe_for_display = True


class PrintTemplateNotFoundError(PrintingError):
    """Raised when a print template is not found."""


class PrintPermissionError(PrintingError):
    """Raised when a user or company cannot access a print resource."""


class TemplateValidationError(PrintingError):
    """Raised when template validation fails."""


class PDFNotSupportedError(PrintingError):
    """Raised when a continuous-paper template cannot be exported as PDF."""


class PrintableDocumentNotRegisteredError(PrintingError):
    """Raised when a printable document type is not registered."""
