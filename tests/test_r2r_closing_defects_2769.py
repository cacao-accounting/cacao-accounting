# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2769: contrato de longitud de reglas manuales y etiquetas de reportes."""

from __future__ import annotations

from cacao_accounting.database import DocumentTaxLine
from cacao_accounting.reportes.services import FinancialReportFilters, get_balance_sheet_report
from cacao_accounting.fiscal_persistence_service import _document_tax_line_rule_id
from cacao_accounting.reportes.helpers import REPORT_SUMMARY_LABELS_ES


def test_identificador_de_linea_fiscal_manual_respeta_la_columna():
    """Un source_rule_id largo de la UI no excede String(26) en PostgreSQL."""
    column_length = DocumentTaxLine.__table__.c.rule_id.type.length
    rule_id = _document_tax_line_rule_id({"source_rule_id": "MANUAL-" + "a" * 36})
    assert rule_id is not None
    assert len(rule_id) <= column_length
    assert rule_id.startswith("MANUAL-")
    assert _document_tax_line_rule_id({"source_rule_id": "  "}) is None


def test_etiquetas_de_resumen_de_reportes_estan_en_espanol():
    """Las claves técnicas se resuelven a msgids en español para _()."""
    assert REPORT_SUMMARY_LABELS_ES["assets"] == "Activos"
    assert REPORT_SUMMARY_LABELS_ES["net_profit"] == "Utilidad neta"
    assert REPORT_SUMMARY_LABELS_ES["operating_adjustments"] == "Ajustes de operación"
    assert all(value != key for key, value in REPORT_SUMMARY_LABELS_ES.items())


def test_balance_general_traduce_etiqueta_de_utilidad(entorno_contable_aislado):
    """El nombre del summary no sombrea el gettext `_` dentro de get_balance_sheet_report."""
    app = entorno_contable_aislado.app
    with app.app_context():
        report = get_balance_sheet_report(FinancialReportFilters(company="cacao", ledger="DEFAULT_BOOK"))
        assert "Utilidad del período" in [row.values.get("account_name") for row in report.rows]
