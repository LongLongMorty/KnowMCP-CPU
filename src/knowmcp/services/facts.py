"""Fact lookup service: query table cells by row/column labels."""

from __future__ import annotations

from ..vectorstore.base import VectorStore


class FactsService:
    """Query structured table facts by row and column labels."""

    def __init__(self, store: VectorStore) -> None:
        self._store = store

    def lookup(
        self,
        collection: str,
        row: str,
        col: str,
        source: str | None = None,
        page: int | None = None,
        limit: int = 20,
        include_abstain: bool = False,
    ) -> list[dict]:
        """Find table cells matching row and column label patterns.

        Args:
            collection: Collection name.
            row: Row label pattern (supports partial/fuzzy match).
            col: Column label pattern (supports partial/fuzzy match).
            source: Optional source path filter (partial match).
            page: Optional page number filter.
            limit: Maximum results to return (1..50).
            include_abstain: Include facts whose table quality is ``abstain``.

        Returns:
            List of dicts with keys:
                - value: Cell text (str)
                - value_num: Parsed numeric value (float | None)
                - unit: Unit from table context (str | None)
                - review_required: True for review/abstain table quality
                - table_quality: Quality dict (None for old facts)
                - citation: Dict with source_path, page, table_index, table_id,
                  table_source, sheet, table_quality, row_label, col_label, chunk_id.
        """
        # Delegate to the store; SqliteVectorStore implements this, others
        # may raise NotImplementedError.
        lookup_facts = getattr(self._store, "lookup_facts", None)
        if lookup_facts is None:
            return []
        return lookup_facts(
            collection, row, col, source, page, limit, include_abstain
        )

