# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Paquete del módulo bancos.

Expone únicamente el blueprint que registra la aplicación. Los servicios,
rutas y modelos se importan desde sus módulos explícitos.
"""

from __future__ import annotations

from cacao_accounting.bancos.routes import bancos as bancos

__all__ = ["bancos"]
