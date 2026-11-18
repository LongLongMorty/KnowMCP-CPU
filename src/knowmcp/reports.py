"""Report directory and conservative, opt-in source selection (no embeddings)."""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .models import SearchFilter
from .services.retrieval import effective_mode
from .vectorstore.base import SearchMode

_FY = re.compile(r"(?<!\d)(20\d{2})\s*(?:[/／]\s*((?:20)?\d{2})|[-–]\s*(20\d{2}))(?!\d)")
_TYPES = {"annual": ("年报", "annual report"),
          "interim": ("中期报告", "半年报", "interim report")}
_TRAD = str.maketrans("聯團報華國業銀臺電", "联团报华国业银台电")


def normal(text: str) -> str:
    return "".join(unicodedata.normalize("NFKC", text).translate(_TRAD).lower().split())


def fiscal_years(text: str) -> list[str]:
    years = []
    for match in _FY.finditer(text):
        start = int(match[1])
        end = int(match[2] or match[3])
        if end < 100:
            end += start // 100 * 100
        if end == start + 1:
            years.append(f"{start}/{end % 100:02d}")
    return list(dict.fromkeys(years))


def report_id(collection: str, source: str) -> str:
    return hashlib.sha256(f"{collection}\0{source}".encode()).hexdigest()[:24]


def infer_report(blocks) -> dict | None:
    # Cover first: never identify a report using another year's comparative
    # columns or a reference to a previous report deep inside the document.
    cover = "\n".join(b.text for b in blocks if b.metadata.get("page", 1) <= 3)[:12000]
    text = normal(cover)
    kinds = [kind for kind, names in _TYPES.items() if any(normal(n) in text for n in names)]
    if len(kinds) != 1:
        return None
    years = fiscal_years(cover)
    entity = None
    for line in cover.splitlines()[:30]:
        match = re.search(r"([\w\u3400-\u9fff &().·-]{2,90}?(?:有限公司|股份公司|Limited|Corporation))", line)
        if match:
            entity = match[1].strip()
            break
    aliases = []
    if entity:
        short = re.sub(r"(?:股份)?有限公司$|\s+Limited$", "", entity)
        aliases = [short, re.sub(r"集[團团]$", "", short)]
        if "联想" in normal(entity):
            aliases.append("Lenovo")
    return {"title": next((line.strip() for line in cover.splitlines() if line.strip()), "报告"),
            "entity": entity, "entity_aliases": list(dict.fromkeys(a for a in aliases if a)),
            "report_type": kinds[0], "fiscal_year": years[0] if len(years) == 1 else None,
            "report_period_end": None, "metadata_origin": "cover", "extraction_version": 1}


class ReportPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str | None = Field(default=None, max_length=500)
    entity: str | None = Field(default=None, max_length=200)
    entity_aliases: list[str] | None = Field(default=None, max_length=30)
    report_type: Literal["annual", "interim", "unknown"] | None = None
    fiscal_year: str | None = None
    report_period_end: date | None = None

    @field_validator("title", "entity")
    @classmethod
    def nonempty(cls, value):
        if value is not None and not value.strip():
            raise ValueError("Use null to clear a field, not an empty string")
        return value.strip() if value else value

    @field_validator("entity_aliases")
    @classmethod
    def aliases(cls, values):
        if values is not None and any(not v.strip() or len(v) > 200 for v in values):
            raise ValueError("Aliases must be nonempty and at most 200 characters")
        return list(dict.fromkeys(v.strip() for v in values)) if values else values

    @field_validator("fiscal_year")
    @classmethod
    def year(cls, value):
        if value is None:
            return None
        years = fiscal_years(value)
        if len(years) != 1 or not _FY.fullmatch(value.strip()):
            raise ValueError("fiscal_year must be consecutive years, e.g. 2025/26")
        return years[0]


class ReportService:
    def __init__(self, state, retrieval, settings):
        self.state = state
        self.retrieval = retrieval
        self.settings = settings

    def list_reports(self, collection: str, *, entity: str | None = None,
                     fiscal_year: str | None = None, report_type: str | None = None) -> dict:
        if report_type not in {None, "annual", "interim", "unknown"}:
            raise ValueError("report_type must be annual, interim or unknown")
        if fiscal_year is not None:
            fiscal_year = ReportPatch(fiscal_year=fiscal_year).fiscal_year
        reports = []
        for row in self.state.report_rows(collection):
            overrides = json.loads(row["overrides"])
            record = {**json.loads(row["inferred"]), **overrides}
            record.update(report_id=row["report_id"], source_path=row["source_path"],
                          file_hash=row["file_hash"], updated_at=row["updated_at"],
                          manually_corrected_fields=sorted(overrides))
            required = ("entity", "fiscal_year", "report_type")
            complete = all(record.get(k) and record[k] != "unknown" for k in required)
            record["confidence"] = "high" if complete else "medium" if record.get("fiscal_year") else "low"
            record["metadata_origin"] = "manual_override" if overrides else "cover"
            aliases = [record.get("entity") or "", *(record.get("entity_aliases") or [])]
            if entity and normal(entity) not in {normal(a) for a in aliases}:
                continue
            if fiscal_year and record.get("fiscal_year") != fiscal_year:
                continue
            if report_type and record.get("report_type") != report_type:
                continue
            reports.append(record)
        return {"collection": collection, "count": len(reports), "reports": reports,
                "catalog_note": "Older indexes require refresh_reports; low-confidence fields need review."}

    def update_report(self, collection: str, report: str, patch: dict) -> dict:
        validated = ReportPatch.model_validate(patch).model_dump(mode="json", exclude_unset=True)
        if not validated:
            raise ValueError("Provide at least one metadata field")
        if "entity" in validated and "entity_aliases" not in validated:
            validated["entity_aliases"] = []
        if not any(r["report_id"] == report for r in self.list_reports(collection)["reports"]):
            raise ValueError("Report not found in this collection")
        self.state.patch_report(collection, report, validated)
        return next(r for r in self.list_reports(collection)["reports"] if r["report_id"] == report)

    def resolve(self, collection: str, query: str, report_ids: list[str] | None = None) -> dict:
        if not query.strip():
            raise ValueError("query must not be empty")
        if report_ids is not None and (not report_ids or len(report_ids) > 20):
            raise ValueError("Select between 1 and 20 report IDs")
        all_reports = self.list_reports(collection)["reports"]
        years = fiscal_years(query)
        q = normal(query)
        kinds = [k for k, names in _TYPES.items() if any(normal(n) in q for n in names)]
        entities = {r.get("entity") for r in all_reports if r.get("entity") and any(
            normal(a) in q for a in [r["entity"], *(r.get("entity_aliases") or [])] if a
        )}
        requested = {"fiscal_years": years, "report_types": kinds, "entities": sorted(entities)}

        def decision(action, reason, candidates, confidence="low"):
            return {"action": action, "reason": reason, "confidence": confidence,
                    "requested_scope": requested, "candidates": candidates,
                    "report_ids": [r["report_id"] for r in candidates] if action == "search" else [],
                    "selection": "manual" if report_ids is not None else "automatic"}

        if not all_reports:
            return decision("needs_catalog", "No indexed reports; refresh the directory after indexing.", [])
        candidates = all_reports
        if report_ids is not None:
            selected = set(report_ids)
            candidates = [r for r in all_reports if r["report_id"] in selected]
            if len(candidates) != len(selected):
                raise ValueError("Unknown report ID or report belongs to another collection")
            missing_year = (all(r.get("fiscal_year") for r in candidates)
                            and not set(years).issubset({r["fiscal_year"] for r in candidates}))
            missing_type = (all(r.get("report_type") not in {None, "unknown"} for r in candidates)
                            and not set(kinds).issubset({r["report_type"] for r in candidates}))
            missing_entity = (all(r.get("entity") for r in candidates)
                              and not entities.issubset({r["entity"] for r in candidates}))
            if missing_year or missing_type or missing_entity:
                return decision("conflict", "Selection does not cover every explicitly requested report scope.", candidates)
            if any((years and r.get("fiscal_year") and r["fiscal_year"] not in years)
                   or (len(kinds) == 1 and r.get("report_type") not in {None, "unknown", kinds[0]})
                   or (entities and r.get("entity") and r["entity"] not in entities) for r in candidates):
                return decision("conflict", "Explicit report selection contradicts the requested scope.", candidates)
            return decision("search", "User selected these reports explicitly.", candidates, "high")
        # Unknown metadata stays visible as a candidate; it must not be silently
        # discarded in favor of an apparently unique, more complete record.
        candidates = [r for r in candidates if
                      (not years or not r.get("fiscal_year") or r["fiscal_year"] in years)
                      and (len(kinds) != 1 or r.get("report_type") in {None, "unknown", kinds[0]})
                      and (not entities or not r.get("entity") or r["entity"] in entities)]
        if not candidates:
            return decision("no_match", "No report matches the explicit scope; no fallback to other years.", [])
        remainder = _FY.sub("", query)
        if re.search(r"20\d{2}", remainder):
            return decision("needs_selection", "Calendar year/date is not a confirmed fiscal-year selection.", candidates, "medium")
        if len(years) == len(kinds) == len(entities) == len(candidates) == 1 and candidates[0]["confidence"] == "high":
            return decision("search", "Company, fiscal year and report type are explicit and uniquely matched.", candidates, "high")
        return decision("needs_selection", "Ambiguous, incomplete or multiple report matches; choose report IDs.", candidates, "medium")

    def search(self, collection: str, query: str, *, report_ids: list[str] | None = None,
               limit: int = 5, mode: str = "hybrid", rerank: bool = True) -> dict:
        mode_value = SearchMode(mode)
        if not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100")
        scope = self.resolve(collection, query, report_ids)
        results = []
        if scope["action"] == "search":
            sources = [r["source_path"] for r in scope["candidates"]]
            results = self.retrieval.search(collection, query, limit=limit, mode=mode_value,
                                            rerank=rerank, search_filter=SearchFilter(sources=sources))
        covered = {r.source_path for r in results}
        return {"collection": collection, "query": query, "scope": scope,
                "count": len(results), "results": [r.model_dump(mode="json") for r in results],
                "effective_mode": effective_mode(mode_value, self.retrieval._embedding.supports_sparse,
                                                  self.settings.store.backend == "sqlite" and self.settings.store.keyword_search),
                "truncated": any(r.truncated for r in results),
                "reports_without_results": [r["report_id"] for r in scope["candidates"]
                                            if scope["action"] == "search" and r["source_path"] not in covered]}
