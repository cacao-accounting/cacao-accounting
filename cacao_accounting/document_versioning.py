# SPDX-License-Identifier: Apache-2.0
"""Shared guards for optimistic locking of editable business documents."""

from __future__ import annotations

from typing import Any

from flask import flash
from sqlalchemy.orm.exc import StaleDataError

from cacao_accounting.database import database
from cacao_accounting.i18n import _


def check_document_version(document: Any, submitted_version: str | None) -> bool:
    """Reject a missing, malformed, or stale version before changing a document."""
    try:
        expected = int(submitted_version) if submitted_version not in (None, "") else 0
    except (TypeError, ValueError):
        expected = 0

    if expected > 0 and expected == int(getattr(document, "version", 0) or 0):
        return True

    reject_stale_document_edit()
    return False


def reject_stale_document_edit() -> None:
    """Roll back an edit and report that another writer changed the document."""
    database.session.rollback()
    flash(_("El documento fue modificado por otro usuario. Recargue la página e intente nuevamente."), "danger")


def commit_document_edit() -> bool:
    """Commit a document edit, converting a concurrent ORM version conflict to a controlled result."""
    try:
        database.session.commit()
    except StaleDataError:
        reject_stale_document_edit()
        return False
    return True
