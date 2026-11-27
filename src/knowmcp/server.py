from __future__ import annotations

import hashlib
import time
from collections.abc import Sequence
from functools import partial
from typing import Any

import anyio
from mcp.server.fastmcp import Context, FastMCP

from .app import get_app
from .config import get_settings
from .db_schema import SchemaVersionError
from .http_guards import AuthGuard, HostGuard, validate_binding
from .logging import get_logger, setup_logging
from .models import ContentType
from .services.retrieval import effective_mode
from .table_quality import facts_warning_for, warning_for_quality
from .tasks import get_task_manager
from .vectorstore.base import SearchMode

logger = get_logger(__name__)

_settings = get_settings()
mcp: FastMCP = FastMCP(
    name=_settings.server.name,
    instructions=_settings.server.instructions,
    host=_settings.server.host,
    port=_settings.server.port,
)


async def _run(func, *args, **kwargs):
    return await anyio.to_thread.run_sync(partial(func, *args, **kwargs))


def _session_key(ctx: Context | None) -> object | None:
    """Client-scoped ledger identity; object fallback for unknown clients.

    MCP 1.30 has no stable session id.  ``clientInfo`` plus the optional
    ``_meta.client_id`` is stable across reconnects/restarts for the same client
    app, so the ledger can be persisted under its hash.  When that identity is
    unavailable, the session object keeps the original process-local behaviour.
    """
    if ctx is None:
        return None
    try:
        params = ctx.session.client_params
        info = params.clientInfo if params is not None else None
        name = str(getattr(info, "name", "") or "").strip()
        version = str(getattr(info, "version", "") or "").strip()
        if name:
            try:
                client_id = str(ctx.client_id or "").strip()
            except Exception:  # noqa: BLE001
                client_id = ""
            raw = f"{name}\x1f{version}\x1f{client_id}"
            return hashlib.sha256(raw.encode("utf-8")).hexdigest()
    except Exception:  # noqa: BLE001
        pass
    try:
        return ctx.session
    except Exception:  # noqa: BLE001
        return None


def _remember(ctx: Context | None, chunk_ids) -> None:
    """Record retrieved chunk ids for answer-attribution checks."""
    key = _session_key(ctx)
    if key is None:
        return
    get_app().ledger.record(key, chunk_ids)


def _parse_content_types(values: Sequence[str] | None) -> list[ContentType] | None:
    if not values:
        return None
    result: list[ContentType] = []
    for value in values:
        try:
            result.append(ContentType(value))
        except ValueError:
            continue
    return result or None


def _parse_mode(value: str) -> SearchMode:
    try:
        return SearchMode(value)
    except ValueError:
        return SearchMode.HYBRID


def _result_payload(result) -> dict[str, Any]:
    """Serialise a search result, forcing review warnings into the text.

    ``citation.location.table_quality`` is not enough on its own: readers treat
    metadata as inert and quote the grid anyway.  Prepending the warning to
    ``text`` is the channel that measurably changes behaviour.
    """
    payload = result.model_dump(mode="json")
    location = payload.get("citation", {}).get("location", {})
    warning = warning_for_quality(location.get("table_quality"))
    if warning:
        payload["text"] = f"{warning}\n\n{payload.get('text', '')}"
    return payload


def _table_source_payload(result) -> dict[str, Any]:
    """Parsed table plus the independent source words for verification."""
    meta = result.metadata
    raw = meta.get("table_raw")
    if raw is None and result.content_type == ContentType.IMAGE:
        # Image chunks are raw OCR text already; the grid is the parsed view.
        raw = result.text
    return {
        "status": "ok",
        "collection": result.collection,
        "chunk_id": result.id,
        "source_path": result.source_path,
        "relative_path": result.relative_path,
        "parsed": result.text,
        "raw": raw,
        "table_bbox": meta.get("table_bbox"),
        "page_size": meta.get("page_size"),
        "image_size": meta.get("image_size"),
        "table_quality": result.citation["location"].get("table_quality"),
    }


def _facts_payload(results: list[dict[str, Any]]) -> dict[str, Any]:
    """Serialise ``lookup_facts`` results with the warning first.

    ``review_required`` alone is a field next to the value and readers skip it;
    putting the instruction at the top of the payload makes it part of the text
    the model actually reads.
    """
    payload: dict[str, Any] = {"results": results, "count": len(results)}
    warning = facts_warning_for(results)
    if warning:
        payload = {"warning": warning, **payload}
    return payload


def _should_run_async(settings, text: str | None = None) -> bool:
    """Whether an add* tool should run in the background.

    ``add_url`` (text is None) always runs in the background; ``add_text`` only
    when the payload is large enough that embedding could exceed a client's
    tool-call timeout.
    """
    if not settings.server.mcp_index_async:
        return False
    if text is None:
        return True
    return len(text) >= settings.server.add_text_async_chars


@mcp.tool()
async def search(
    collection: str,
    query: str,
    limit: int = 5,
    mode: str = "hybrid",
    content_types: list[str] | None = None,
    path_prefix: str | None = None,
    filter: str | None = None,
    rerank: bool = True,
    ctx: Context | None = None,
) -> dict[str, Any]:
    """Search a knowledge collection and return the most relevant chunks.

    Args:
        collection: target collection / knowledge base name.
        query: natural-language or code search query.
        limit: maximum number of chunks to return.
        mode: retrieval mode, one of "hybrid", "dense", "sparse".
        content_types: optional filter, e.g. ["markdown", "code"].
        path_prefix: optional filter on relative source path.
        filter: optional filter expression, e.g. "type=code AND lang=python".
        rerank: whether to rerank candidates before returning (default true).
    """
    app = get_app()
    started = time.perf_counter()
    results = await _run(
        app.retrieval.search,
        collection,
        query,
        limit=limit,
        mode=_parse_mode(mode),
        content_types=_parse_content_types(content_types),
        path_prefix=path_prefix,
        filter_expr=filter,
        rerank=rerank,
    )
    _remember(ctx, [result.id for result in results])
    elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
    return {
        "collection": collection,
        "query": query,
        "mode": mode,
        "effective_mode": effective_mode(_parse_mode(mode), app.embedding.supports_sparse,
                                         app.settings.store.backend == "sqlite" and app.settings.store.keyword_search),
        "count": len(results),
        "elapsed_ms": elapsed_ms,
        "truncated": any(result.truncated for result in results),
        "results": [_result_payload(result) for result in results],
    }


@mcp.tool()
async def list_reports(collection: str, entity: str | None = None,
                       fiscal_year: str | None = None, report_type: str | None = None) -> dict:
    """List report IDs and reviewed/cover metadata before selecting a report."""
    return await _run(get_app().reports.list_reports, collection, entity=entity,
                      fiscal_year=fiscal_year, report_type=report_type)


@mcp.tool()
async def update_report(collection: str, report_id: str, metadata: dict) -> dict:
    """Correct report metadata (entity, aliases, fiscal_year, report_type, title, period end)."""
    return await _run(get_app().reports.update_report, collection, report_id, metadata)


@mcp.tool()
async def refresh_reports(collection: str) -> dict:
    """Backfill the report directory from indexed PDF covers without re-embedding."""
    return await _run(get_app().pipeline.refresh_reports, collection)


@mcp.tool()
async def search_reports(collection: str, query: str, report_ids: list[str] | None = None,
                         limit: int = 5, mode: str = "hybrid", rerank: bool = True,
                         ctx: Context | None = None) -> dict:
    """Search selected reports. Follow scope.action: clarify needs_selection/conflict;
    never answer from another year or silently fall back to unrestricted search.
    Automatic search requires a unique company, explicit fiscal year and report type.
    """
    payload = await _run(get_app().reports.search, collection, query, report_ids=report_ids,
                         limit=limit, mode=mode, rerank=rerank)
    _remember(ctx, [
        item.get("id") for item in payload.get("results", [])
        if isinstance(item, dict)
    ])
    return payload


@mcp.tool()
async def read_context(
    collection: str, chunk_id: str, before: int = 1, after: int = 1,
    max_chars: int = 6000, ctx: Context | None = None,
) -> dict[str, Any]:
    """Read a search result's full indexed text and neighboring chunks.

    Use result.id or citation.chunk_id. Neighbors are restricted to the same
    source and indexed content version, returned in document order. before/after
    are 0..5; max_chars is 1..12000. The anchor gets budget first. Cite each
    chunk's citation location. This reads stored text, not arbitrary local files.
    If not_found, search again: document updates can replace chunk IDs.
    """
    payload = await _run(get_app().retrieval.read_context, collection, chunk_id,
                         before=before, after=after, max_chars=max_chars)
    _remember(ctx, [
        item.get("id") for item in payload.get("results", [])
        if isinstance(item, dict)
    ])
    return payload


@mcp.tool()
async def read_context_by_parent(
    collection: str, chunk_id: str, max_chars: int = 6000,
    ctx: Context | None = None,
) -> dict[str, Any]:
    """Read the complete parent structural unit of a search result.

    Returns the whole structural unit holding the chunk instead of a fixed
    neighbor window: a table chunk returns all rows of that table; a PDF page
    chunk returns that page's text plus its tables; a section chunk returns the
    section and its subsections, stopping at the next same-level or higher
    heading; slide/sheet chunks return the slide/sheet. The anchor is always
    kept; if the unit exceeds max_chars (1..12000) the nearest chunks fill the
    rest. Content indexed before this feature falls back to one neighbor each
    side. Use result.id or citation.chunk_id.
    """
    payload = await _run(get_app().retrieval.read_context_by_parent,
                         collection, chunk_id, max_chars=max_chars)
    _remember(ctx, [
        item.get("id") for item in payload.get("results", [])
        if isinstance(item, dict)
    ])
    return payload


@mcp.tool()
async def read_table_source(
    collection: str, chunk_id: str, ctx: Context | None = None
) -> dict[str, Any]:
    """Return a table's parsed Markdown and the original source words.

    Use this when table_quality is review/abstain, or before quoting any number
    from a table. ``parsed`` is the indexed Markdown; ``raw`` is the source words
    in reading order (PDF text layer) or the OCR text (image), without cell
    assignment. Compare the two before trusting a value. ``table_bbox`` /
    ``page_size`` locate the region in the original PDF (points); ``image_size``
    applies to images (pixels).
    """
    results = await _run(get_app().store.read_context, collection, chunk_id, 0, 0)
    if not results:
        return {"status": "not_found", "collection": collection, "chunk_id": chunk_id}
    _remember(ctx, [results[0].id])
    return _table_source_payload(results[0])


@mcp.tool()
async def lookup_facts(
    collection: str, row: str, col: str, source: str | None = None,
    page: int | None = None, limit: int = 20, include_abstain: bool = False,
    include_review: bool = False, table_id: str | None = None,
    ctx: Context | None = None,
) -> dict[str, Any]:
    """Look up native-PDF table cells by row and column label (partial match).

    Returns each cell's exact value, value_num, unit, table_quality and
    review_required, with a citation of source_path, page, table_index,
    row_label, col_label and chunk_id. Matching is substring-based:
    row='坏账' matches '减：坏账准备'. Use source (path substring), page or
    table_id to narrow. Check citation.row_label/col_label before answering:
    several tables may share labels.

    Values from tables flagged review/abstain are withheld by default:
    value and value_num are null, suppressed=true, and the payload starts with
    a warning. Verify with search or read_context first, or pass
    include_review=True to get the unverified values anyway.
    include_abstain=True also returns facts whose table quality is abstain.
    limit is 1..50.
    """
    results = await _run(
        get_app().facts.lookup,
        collection,
        row,
        col,
        source=source,
        page=page,
        limit=limit,
        include_abstain=include_abstain,
        include_review=include_review,
        table_id=table_id,
    )
    _remember(ctx, [
        (item.get("citation") or {}).get("chunk_id")
        for item in results
        if isinstance(item, dict)
    ])
    return _facts_payload(results)


@mcp.tool()
async def submit_answer(
    collection: str,
    question: str,
    answer: str,
    citations: list[dict[str, Any] | str] | None = None,
    claims: list[dict[str, Any]] | None = None,
    ctx: Context | None = None,
) -> dict[str, Any]:
    """Record a final answer together with the evidence it used.

    Call this after composing an answer, before returning it to the user.
    ``citations`` may be chunk ids or objects with ``chunk_id`` and an optional
    ``quote``. A quote is checked against the chunk text; a fabricated quote or
    a missing chunk makes the record ``partial`` or ``invalid``.

    ``claims`` may list ``{"text": ..., "citations": [...]}`` for per-claim
    attribution; each ``text`` must be a sentence/line that appears in
    ``answer``. When omitted, the answer is split into claims automatically and
    checked against ``citations``. ``support.status`` reports whether each claim
    has lexical/numeric support; ``status`` is the overall verdict and a
    top-level ``warning`` appears for partial/unsupported claims. This is not
    semantic entailment.

    ``feedback`` turns each failed claim/citation into an actionable message
    (reason, missing numbers/units, a suggested quote and next action), and
    ``retry`` reports ``attempt``, ``max_attempts``, ``retryable`` and
    ``do_not_retry``. When ``do_not_retry`` is true, stop resubmitting and
    either fix the named issue or return an explicit evidence-gap note.
    """
    return await _run(
        get_app().audit.submit,
        collection,
        question,
        answer,
        citations,
        claims,
        session_key=_session_key(ctx),
    )


@mcp.tool()
async def list_answer_audits(
    collection: str | None = None, limit: int = 20
) -> dict[str, Any]:
    """List recorded answer attributions, newest first (limit 1..100)."""
    return await _run(get_app().audit.list, collection, limit)


@mcp.tool()
async def get_answer_audit(audit_id: str) -> dict[str, Any]:
    """Return one recorded answer attribution."""
    record = await _run(get_app().audit.get, audit_id)
    if record is None:
        return {"status": "not_found", "audit_id": audit_id}
    return record


@mcp.tool()
async def search_across(
    collections: list[str],
    query: str,
    limit: int = 5,
    mode: str = "hybrid",
    content_types: list[str] | None = None,
    path_prefix: str | None = None,
    filter: str | None = None,
    rerank: bool = True,
    ctx: Context | None = None,
) -> dict[str, Any]:
    """Search multiple collections at once and merge the results.

    Args:
        collections: collection names to search.
        query: natural-language or code search query.
        limit: maximum number of merged chunks to return.
        mode: retrieval mode, one of "hybrid", "dense", "sparse".
        content_types: optional filter, e.g. ["markdown", "code"].
        path_prefix: optional filter on relative source path.
        filter: optional filter expression, e.g. "type=markdown AND path^=docs/".
        rerank: whether to rerank candidates before returning (default true).
    """
    app = get_app()
    started = time.perf_counter()
    results = await _run(
        app.retrieval.search_many,
        collections,
        query,
        limit=limit,
        mode=_parse_mode(mode),
        content_types=_parse_content_types(content_types),
        path_prefix=path_prefix,
        filter_expr=filter,
        rerank=rerank,
    )
    _remember(ctx, [result.id for result in results])
    elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
    return {
        "collections": collections,
        "query": query,
        "mode": mode,
        "effective_mode": effective_mode(_parse_mode(mode), app.embedding.supports_sparse,
                                         app.settings.store.backend == "sqlite" and app.settings.store.keyword_search),
        "count": len(results),
        "elapsed_ms": elapsed_ms,
        "truncated": any(result.truncated for result in results),
        "results": [_result_payload(result) for result in results],
    }


@mcp.tool()
async def index_path(
    collection: str,
    path: str,
    include: list[str] | None = None,
    exclude: list[str] | None = None,
    content_types: list[str] | None = None,
    force: bool = False,
    keep_synced: bool | None = None,
) -> dict[str, Any]:
    """Index a local file or directory into a collection (incremental by default).

    Args:
        collection: destination collection / knowledge base name.
        path: absolute or relative path to a file or directory.
        include: glob patterns to include (default: everything).
        exclude: glob patterns to exclude.
        content_types: restrict to given content types, e.g. ["markdown", "code"].
        force: reindex even unchanged files.
        keep_synced: for a directory, keep it in sync afterwards (re-scanned at
            startup and periodically; see sync_status). Default: server setting
            (on). Pass false for a one-off import.
    """
    app = get_app()
    if get_settings().server.mcp_index_async:
        manager = get_task_manager()
        task_id = manager.submit(
            lambda: app.sync.index_and_register(
                collection,
                path,
                keep_synced=keep_synced,
                include=include,
                exclude=exclude,
                content_types=_parse_content_types(content_types),
                force=force,
                progress=manager.report,
            ).model_dump(mode="json"),
            label=f"{collection}: {path}",
        )
        return {
            "collection": collection,
            "path": path,
            "task_id": task_id,
            "status": "queued",
            "poll_after_seconds": 2,
            "hint": "poll task_status(task_id); check outcome and summary.errors when done",
        }
    stats = await _run(
        app.sync.index_and_register,
        collection,
        path,
        keep_synced=keep_synced,
        include=include,
        exclude=exclude,
        content_types=_parse_content_types(content_types),
        force=force,
    )
    return stats.model_dump(mode="json")


@mcp.tool()
async def sync(collection: str | None = None) -> dict[str, Any]:
    """Re-scan registered folders now and apply changes (new / edited / deleted
    files). Runs in the background; poll task_status(task_id). Unchanged files
    are skipped cheaply, so this is safe to call any time.

    Args:
        collection: only this collection's folders (default: all).
    """
    app = get_app()
    sources = app.sync.sources(collection)
    if not sources:
        return {
            "status": "no_sources",
            "hint": "index a folder with index_path(...) first; folders are registered automatically",
        }
    return {"status": "queued", "sources": len(sources), "task_id": app.sync.submit(collection)}


@mcp.tool()
async def sync_status(collection: str | None = None) -> dict[str, Any]:
    """Show folders kept in sync and when/how each was last synced.

    Each source has last_sync_at (unix time), last_status (ok | partial |
    error | missing) and last_error.
    """
    return get_app().sync.status(collection)


@mcp.tool()
async def unsync(collection: str, path: str | None = None) -> dict[str, Any]:
    """Stop keeping a folder in sync (its indexed content is kept).

    Args:
        collection: collection name.
        path: folder to stop syncing (default: every folder of the collection).
    """
    removed = get_app().sync.unregister(collection, path)
    return {"collection": collection, "path": path, "removed": removed}


@mcp.tool()
async def task_status(task_id: str) -> dict[str, Any]:
    """Inspect async import progress and outcome; wait poll_after_seconds before retrying.

    status done means execution ended: check outcome (success, partial_success,
    failed) and summary.errors (including nested sync failures). error is an uncaught failure. interrupted means a
    server restart; inspect available content and retry incrementally, not force.
    Successful per-file writes may be searchable before the whole import ends.
    """
    task = get_task_manager().get(task_id)
    if task is None:
        return {"task_id": task_id, "status": "not_found"}
    return task


@mcp.tool()
async def add_text(
    collection: str,
    text: str,
    source: str,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Add a raw text document directly to a collection.

    Args:
        collection: destination collection name.
        text: document content.
        source: logical source identifier (used for updates/deletes).
        metadata: optional metadata attached to the chunk.
    """
    app = get_app()
    settings = get_settings()
    if _should_run_async(settings, text):
        task_id = get_task_manager().submit(
            lambda: {
                "collection": collection,
                "source": source,
                "chunks_written": app.pipeline.add_text(
                    collection, text, source=source, metadata=metadata
                ),
            }
        )
        return {
            "collection": collection,
            "source": source,
            "task_id": task_id,
            "status": "queued",
            "hint": "large add_text ran in the background; poll task_status(task_id)",
        }
    count = await _run(
        app.pipeline.add_text, collection, text, source=source, metadata=metadata
    )
    return {"collection": collection, "source": source, "chunks_written": count}


@mcp.tool()
async def add_url(
    collection: str,
    url: str,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Fetch a web page and index its text content into a collection.

    Args:
        collection: destination collection name.
        url: page URL to fetch.
        metadata: optional metadata attached to every chunk.
    """
    app = get_app()
    settings = get_settings()
    if _should_run_async(settings):
        task_id = get_task_manager().submit(
            lambda: {
                "collection": collection,
                "url": url,
                "chunks_written": app.pipeline.add_url(
                    collection, url, metadata=metadata
                ),
            }
        )
        return {
            "collection": collection,
            "url": url,
            "task_id": task_id,
            "status": "queued",
            "hint": "add_url runs in the background; poll task_status(task_id)",
        }
    count = await _run(
        app.pipeline.add_url, collection, url, metadata=metadata
    )
    return {"collection": collection, "url": url, "chunks_written": count}


@mcp.tool()
async def list_collections() -> dict[str, Any]:
    """List all knowledge collections with their file/chunk/vector counts."""
    app = get_app()

    def _collect() -> list[dict[str, Any]]:
        names = app.store.list_collections()
        return [app.pipeline.collection_stats(name) for name in names]

    collections = await _run(_collect)
    return {"count": len(collections), "collections": collections}


@mcp.tool()
async def create_collection(name: str, recreate: bool = False, description: str | None = None) -> dict[str, Any]:
    """Create a knowledge collection.

    Args:
        name: collection name.
        recreate: drop and recreate if it already exists.
        description: optional scope description, up to 2000 characters.
    """
    app = get_app()
    if description is not None and len(description) > 2000:
        raise ValueError("知识库描述不能超过 2000 字符")
    await _run(app.pipeline.ensure_collection, name, recreate=recreate)
    if description is not None:
        await _run(app.pipeline.set_collection_description, name, description)
    return {"collection": name, "created": True, "recreated": recreate}


@mcp.tool()
async def describe_collection(collection: str, description: str) -> dict[str, Any]:
    """Set a knowledge base's scope description (up to 2000 characters), so agents can choose relevant sources."""
    await _run(get_app().pipeline.set_collection_description, collection, description)
    return {"collection": collection, "description": description.strip()}


@mcp.tool()
async def retry_failed(task_id: str) -> dict[str, Any]:
    """Retry only failed files recorded by a finished import. Ask the user before retrying if it requires changing settings. Returns a new task_id; poll task_status."""
    manager = get_task_manager()
    task = manager.get(task_id)
    if not task or task["status"] in {"queued", "running"}:
        raise ValueError("原任务不存在或尚未结束")
    result = task.get("result") or {}
    if not any(item.get("retryable") for item in result.get("failed_files", [])):
        raise ValueError("没有可重试的失败文件")
    new_id = manager.submit(lambda: get_app().pipeline.retry_failed(result, manager.report), label="重试失败文件")
    return {"task_id": new_id, "status": "queued", "poll_after_seconds": 2}


@mcp.tool()
async def delete_collection(name: str) -> dict[str, Any]:
    """Delete a knowledge collection and its manifest entries."""
    app = get_app()
    await _run(app.pipeline.delete_collection, name)
    return {"collection": name, "deleted": True}


@mcp.tool()
async def delete_document(collection: str, source: str) -> dict[str, Any]:
    """Delete a single document (by its source identifier) from a collection."""
    app = get_app()
    await _run(app.pipeline.delete_document, collection, source)
    return {"collection": collection, "source": source, "deleted": True}


@mcp.tool()
async def collection_stats(collection: str) -> dict[str, Any]:
    """Return file/chunk/vector counts for a collection."""
    app = get_app()
    return await _run(app.pipeline.collection_stats, collection)


@mcp.tool()
async def health() -> dict[str, Any]:
    """Report health of the embedding provider and vector store."""
    app = get_app()
    return (await _run(app.health)).model_dump(mode="json")


def _mcp_lifespan(_app):
    """Starlette lifespan: start/stop the Streamable HTTP session manager.

    ``session_manager.run()`` returns an async context manager, which is exactly
    what Starlette's ``lifespan`` expects (this mirrors FastMCP's own usage).
    """
    return mcp.session_manager.run()


def build_mcp_app(rest_app=None):
    """One uvicorn app per port serving:

    - MCP over HTTP+SSE (/sse, /messages/) and Streamable HTTP (/mcp);
    - optionally the plain-HTTP REST API (/api/*) and console page, mounted last,
      so non-MCP agents can use the same address.

    The Streamable HTTP app owns the session-manager lifespan.
    """
    from starlette.applications import Starlette
    from starlette.middleware import Middleware
    from starlette.routing import Mount

    from .config import get_settings

    sse_app = mcp.sse_app()
    streamable_app = mcp.streamable_http_app()
    routes = [*sse_app.routes, *streamable_app.routes]
    if rest_app is not None:
        routes.append(Mount("/", app=rest_app))
    server_settings = get_settings().server
    return Starlette(
        routes=routes,
        lifespan=_mcp_lifespan,
        middleware=[
            # Order matters: host check first (cheap), then auth.
            Middleware(HostGuard, allowed_hosts=server_settings.allowed_hosts),
            Middleware(AuthGuard, token=server_settings.token),
        ],
    )


def main() -> None:
    settings = get_settings()
    setup_logging(settings.server.log_level, settings.server.log_format)

    validate_binding(settings.server.host, settings.server.token)
    if settings.server.host not in {"127.0.0.1", "localhost", "::1", ""}:
        logger.warning(
            "Serving on %s (network-accessible). All requests must send "
            "'Authorization: Bearer <token>'. Add your IP/hostname to "
            "KNOWMCP_SERVER__ALLOWED_HOSTS too.",
            settings.server.host,
        )

    try:
        app = get_app()
    except SchemaVersionError as exc:
        logger.error(
            "无法启动：本地数据库版本比当前程序更新（%s）。请升级 KnowMCP，或恢复升级前的 "
            "备份（同名 .bak 文件）后重试。",
            exc,
        )
        raise SystemExit(2) from exc
    app.bootstrap()
    app.watcher.start()
    app.sync.start()

    if not settings.indexing.allowed_roots:
        logger.warning(
            "KNOWMCP_INDEXING__ALLOWED_ROOTS is empty — index_path (MCP and REST) can "
            "read any local file. Set it to restrict indexing to trusted roots."
        )

    console_app = None
    if settings.ui.enabled or settings.ui.api_on_mcp:
        try:
            from .webui import create_web_app

            console_app = create_web_app(app, settings)
        except Exception:  # noqa: BLE001
            logger.exception("Failed to build Web console; continuing without it")
    if settings.ui.enabled and console_app is not None:
        try:
            from .webui import start_ui_server

            start_ui_server(console_app, settings)
        except Exception:  # noqa: BLE001
            logger.exception("Failed to start Web UI; continuing without it")
    try:
        import uvicorn
    except ImportError:  # pragma: no cover
        logger.error("uvicorn is required to serve MCP; install it (pip install uvicorn)")
        app.close()
        return

    rest_on_mcp = console_app if (settings.ui.api_on_mcp and console_app is not None) else None
    mcp_app = build_mcp_app(rest_on_mcp)
    logger.info(
        "Starting MCP server on %s:%s  (SSE: /sse, Streamable HTTP: /mcp%s)",
        settings.server.host,
        settings.server.port,
        ", REST: /api/*" if rest_on_mcp is not None else "",
    )
    server = uvicorn.Server(
        uvicorn.Config(
            mcp_app,
            host=settings.server.host,
            port=settings.server.port,
            log_level=settings.server.log_level.lower(),
            access_log=False,
        )
    )
    try:
        server.run()
    finally:
        app.close()


if __name__ == "__main__":
    main()
