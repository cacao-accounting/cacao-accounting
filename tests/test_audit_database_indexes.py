"""Pruebas funcionales de clasificación de índices declarados en metadata."""

from sqlalchemy import Column, ForeignKey, Index, Integer, MetaData, Table

from scripts.audit_database_indexes import classify


def test_classify_reports_duplicate_prefix_and_uncovered_foreign_key() -> None:
    """Clasifica duplicados exactos, prefijos y FK sin cobertura."""
    metadata = MetaData()
    parent = Table("parent", metadata, Column("id", Integer, primary_key=True))
    child = Table(
        "child",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("parent_id", Integer, ForeignKey(parent.c.id)),
        Column("uncovered_parent_id", Integer, ForeignKey(parent.c.id)),
        Column("sequence", Integer),
    )
    duplicate_primary = Index("ix_child_id", child.c.id)
    prefix = Index("ix_child_parent", child.c.parent_id)
    Index("ix_child_parent_sequence", child.c.parent_id, child.c.sequence)

    classified = classify(metadata)

    assert classified["exact_duplicate"] == [("child", duplicate_primary.name, ("id",))]
    assert classified["prefix_candidate"] == [
        ("child", prefix.name, ("parent_id",), "ix_child_parent_sequence", ("parent_id", "sequence"))
    ]
    assert classified["fk_uncovered"] == [("child", "parent", ("uncovered_parent_id",))]
