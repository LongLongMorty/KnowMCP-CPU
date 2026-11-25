from __future__ import annotations

import os
import re
import shutil
import threading
from functools import partial
from pathlib import Path

import anyio
import uvicorn
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route

from .config import Settings
from .http_guards import HostGuard
from .logging import get_logger
from .parsers import BINARY_EXTENSIONS, looks_binary
from .services.retrieval import effective_mode
from .tasks import TaskManager, get_task_manager

# Directories the console never uploads when a folder is dropped/selected.
IGNORED_DIR_NAMES = frozenset({
    ".git", ".svn", ".hg", ".venv", "venv", "node_modules", "__pycache__",
    ".idea", ".vscode", "dist", "build", "target",
})

logger = get_logger(__name__)

_UNSAFE_NAME_CHARS = set('<>:"/\\|?*')


def _safe_collection(name: str) -> str:
    name = (name or "").strip()
    if not name or len(name) > 255:
        raise ValueError("集合名不能为空且不超过 255 个字符")
    if ".." in name or any(ch in _UNSAFE_NAME_CHARS for ch in name):
        raise ValueError("集合名包含非法字符")
    return name


def _safe_relative(raw: str) -> Path:
    parts = [
        p
        for p in re.split(r"[\\/]+", raw or "")
        if p and p not in {".", ".."} and ":" not in p
    ]
    if not parts:
        raise ValueError("无效的文件名")
    return Path(*parts)


def create_web_app(app, settings: Settings, tasks: TaskManager | None = None) -> Starlette:
    tasks = tasks or get_task_manager()
    corpus_dir = settings.corpus_dir
    max_bytes = settings.indexing.max_file_bytes

    async def run(fn, *args, **kwargs):
        return await anyio.to_thread.run_sync(partial(fn, *args, **kwargs))

    def folder_bytes(folder: Path) -> int:
        total = 0
        for current, _dirs, names in os.walk(folder):
            for name in names:
                try:
                    total += (Path(current) / name).stat().st_size
                except OSError:
                    pass
        return total

    def upload_precheck(base: Path, name: str, declared: int | None) -> JSONResponse | None:
        """Reject uploads that can never be indexed or would exhaust the disk."""
        idx = settings.indexing
        suffix = Path(name).suffix.lower()
        if suffix in BINARY_EXTENSIONS:
            return json_error(
                f"不支持的文件类型 {suffix}：{name}", 415, "unsupported_type",
                "请转换为 PDF/Word/Excel/PowerPoint/Markdown/文本等受支持格式后再上传",
            )
        if declared is not None and declared > idx.max_file_bytes:
            return json_error(
                f"文件超过上限 {idx.max_file_bytes} 字节", 413, "file_too_large",
                "拆分文件或调整大小上限后重新上传",
            )
        incoming = declared or 0
        if idx.max_upload_collection_bytes and base.exists():
            used = folder_bytes(base)
            if used + incoming > idx.max_upload_collection_bytes:
                return json_error(
                    "该知识库上传内容已达容量上限", 413, "collection_quota_exceeded",
                    "删除不需要的文件或新建知识库；也可调大 KNOWMCP_INDEXING__MAX_UPLOAD_COLLECTION_BYTES",
                )
        try:
            free = shutil.disk_usage(settings.data_dir).free
        except OSError:
            free = None
        if free is not None and free - incoming < idx.min_free_disk_bytes:
            return json_error(
                "磁盘剩余空间不足", 507, "disk_full", "清理磁盘空间后重试",
            )
        return None

    def json_error(message: str, status: int = 400, code: str = "request_invalid", hint: str = "检查输入后重试") -> JSONResponse:
        return JSONResponse({"error": message, "code": code, "hint": hint}, status_code=status)

    async def index(request: Request) -> Response:
        return HTMLResponse(INDEX_HTML)

    async def health(request: Request) -> Response:
        return JSONResponse((await run(app.health)).model_dump(mode="json"))

    async def capabilities(request: Request) -> Response:
        """What the console may upload: lets the page reject bad files up front."""
        idx = settings.indexing
        return JSONResponse({
            "extensions": sorted(app.pipeline.registry.extensions),
            "blocked_extensions": sorted(BINARY_EXTENSIONS),
            "max_file_bytes": idx.max_file_bytes,
            "max_scan_files": idx.max_scan_files,
            "ignored_dirs": sorted(IGNORED_DIR_NAMES),
        })

    async def collections(request: Request) -> Response:
        names = await run(app.store.list_collections)

        def collect() -> list[dict]:
            return [app.pipeline.collection_stats(name) for name in names]

        return JSONResponse(await run(collect))

    async def create_collection(request: Request) -> Response:
        try:
            payload = await request.json()
            name = _safe_collection(payload.get("name", ""))
            if len(str(payload.get("description", ""))) > 2000:
                raise ValueError("知识库描述不能超过 2000 字符")
        except Exception as exc:  # noqa: BLE001
            return json_error(str(exc))
        recreate = bool(payload.get("recreate", False))
        await run(app.pipeline.ensure_collection, name, recreate=recreate)
        if "description" in payload:
            await run(app.pipeline.set_collection_description, name, str(payload["description"]))
        return JSONResponse({"collection": name, "created": True})

    async def describe_collection(request: Request) -> Response:
        try:
            payload = await request.json()
            await run(app.pipeline.set_collection_description, request.path_params["name"], str(payload.get("description", "")))
        except (ValueError, TypeError) as exc:
            return json_error(str(exc))
        return JSONResponse({"updated": True})

    async def retry_failed(request: Request) -> Response:
        task = tasks.get(request.path_params["task_id"])
        if not task or task["status"] in {"queued", "running"}:
            return json_error("原任务不存在或尚未结束")
        result = task.get("result") or {}
        if not any(item.get("retryable") for item in result.get("failed_files", [])):
            return json_error("没有可重试的失败文件")
        # REST retries must respect the same roots as /api/index, even when
        # the original task was submitted by a privileged local MCP client.
        roots = [Path(p).expanduser().resolve() for p in settings.indexing.allowed_roots] or [settings.data_dir.resolve()]
        for item in result["failed_files"]:
            target = Path(item["source_path"]).resolve()
            if not any(target == root or root in target.parents for root in roots):
                return json_error("该任务来源不在控制台允许目录内，请通过 MCP 重试", 403)
        task_id = tasks.submit(lambda: app.pipeline.retry_failed(result, tasks.report), label="重试失败文件")
        return JSONResponse({"task_id": task_id, "poll_after_seconds": 2})

    async def read_context(request: Request) -> Response:
        try:
            result = await run(app.retrieval.read_context, request.query_params.get("collection", "default"),
                               request.query_params.get("chunk_id", ""),
                               before=int(request.query_params.get("before", "1")),
                               after=int(request.query_params.get("after", "1")),
                               max_chars=int(request.query_params.get("max_chars", "6000")))
        except ValueError as exc:
            return json_error(str(exc))
        return JSONResponse(result)

    async def delete_collection(request: Request) -> Response:
        name = request.path_params["name"]
        await run(app.pipeline.delete_collection, name)
        return JSONResponse({"collection": name, "deleted": True})

    async def collection_stats(request: Request) -> Response:
        name = request.path_params["name"]
        return JSONResponse(await run(app.pipeline.collection_stats, name))

    async def upload(request: Request) -> Response:
        try:
            collection = _safe_collection(request.query_params.get("collection", "default"))
            relative = _safe_relative(
                request.query_params.get("path")
                or request.query_params.get("name", "")
            )
        except Exception as exc:  # noqa: BLE001
            return json_error(str(exc))
        base = (corpus_dir / collection).resolve()
        target = (base / relative).resolve()
        if target != base and base not in target.parents:
            return json_error("非法路径")
        try:
            declared = int(request.headers.get("content-length", ""))
        except ValueError:
            declared = None
        rejected = await run(upload_precheck, base, relative.name, declared)
        if rejected is not None:
            return rejected
        target.parent.mkdir(parents=True, exist_ok=True)

        # Stream the body to disk in chunks (bounded memory for large files).
        temp = target.with_name(target.name + ".part")
        size = 0
        try:
            with temp.open("wb") as handle:
                async for chunk in request.stream():
                    if not chunk:
                        continue
                    size += len(chunk)
                    if size > max_bytes:
                        handle.close()
                        temp.unlink(missing_ok=True)
                        return json_error(f"文件超过上限 {max_bytes} 字节", status=413, code="file_too_large", hint="拆分文件或调整大小上限后重新上传")
                    handle.write(chunk)
        except Exception as exc:  # noqa: BLE001
            temp.unlink(missing_ok=True)
            return json_error(f"写入失败: {exc}", status=500)
        if size == 0:
            temp.unlink(missing_ok=True)
            return json_error("空文件")
        # Unknown extensions are read as text: refuse content that is binary.
        if not app.pipeline.registry.is_supported(target) and looks_binary(temp):
            temp.unlink(missing_ok=True)
            return json_error(
                f"无法识别的二进制文件：{relative.name}", 415, "unsupported_type",
                "请转换为 PDF/Word/Excel/PowerPoint/Markdown/文本等受支持格式后再上传",
            )
        temp.replace(target)
        logger.info("Upload %s -> collection '%s' (%d bytes)", relative, collection, size)

        # index=0 lets the client batch many uploads and trigger one dir-level
        # index afterwards (see /api/reindex).
        do_index = request.query_params.get("index", "1").lower() not in {"0", "false", "no"}
        result: dict = {"collection": collection, "path": relative.as_posix(), "bytes": size}
        if do_index:
            result["task_id"] = tasks.submit(
                lambda: app.pipeline.index_path(
                    collection, str(target), progress=tasks.report
                ).model_dump(mode="json"),
                label=f"{collection}: {relative.as_posix()}",
            )
        return JSONResponse(result)

    async def reindex(request: Request) -> Response:
        try:
            payload = await request.json()
        except Exception:  # noqa: BLE001
            return json_error("invalid JSON body")
        try:
            collection = _safe_collection(payload.get("collection", "default"))
        except Exception as exc:  # noqa: BLE001
            return json_error(str(exc))
        target = (corpus_dir / collection).resolve()
        if not target.is_dir():
            return json_error("该集合还没有上传的文件", status=404)
        force = bool(payload.get("force", False))
        task_id = tasks.submit(
            lambda: app.sync.index_and_register(
                collection, str(target), force=force, progress=tasks.report
            ).model_dump(mode="json"),
            label=f"{collection}（批量索引）",
        )
        logger.info(
            "Reindex collection '%s' from %s (force=%s, task %s)",
            collection,
            target,
            force,
            task_id,
        )
        return JSONResponse({"collection": collection, "path": str(target), "task_id": task_id})

    async def index_path(request: Request) -> Response:
        try:
            payload = await request.json()
        except Exception:  # noqa: BLE001
            return json_error("invalid JSON body")
        try:
            collection = _safe_collection(payload.get("collection", "default"))
        except Exception as exc:  # noqa: BLE001
            return json_error(str(exc))
        path = str(payload.get("path", "")).strip()
        if not path:
            return json_error("缺少 path")
        # The REST surface is exposed over HTTP: restrict it to configured roots
        # (or the managed data dir) so it cannot index arbitrary local files.
        configured = settings.indexing.allowed_roots
        roots = (
            [Path(root).expanduser().resolve() for root in configured]
            if configured
            else [settings.data_dir.resolve()]
        )
        target = Path(path).expanduser().resolve()
        if not any(target == root or root in target.parents for root in roots):
            return json_error("path not allowed", status=403)
        force = bool(payload.get("force", False))
        keep_synced = payload.get("keep_synced")
        task_id = tasks.submit(
            lambda: app.sync.index_and_register(
                collection, path, force=force, progress=tasks.report,
                keep_synced=None if keep_synced is None else bool(keep_synced),
            ).model_dump(mode="json"),
            label=f"{collection}: {path}",
        )
        return JSONResponse({"collection": collection, "path": path, "task_id": task_id})

    async def task_list(request: Request) -> Response:
        """All tracked tasks (newest first) so a refreshed console can rediscover
        background jobs that are still running."""
        try:
            limit = int(request.query_params.get("limit", "50"))
        except ValueError:
            limit = 50
        return JSONResponse(tasks.list(limit))

    async def task_status(request: Request) -> Response:
        task = tasks.get(request.path_params["task_id"])
        if task is None:
            return json_error("task not found", status=404)
        return JSONResponse(task)

    async def search(request: Request) -> Response:
        from .vectorstore.base import SearchMode

        collection = request.query_params.get("collection", "default")
        query = request.query_params.get("q", "").strip()
        if not query:
            return json_error("缺少查询内容 q")
        try:
            limit = max(1, int(request.query_params.get("limit", "5")))
        except ValueError:
            limit = 5
        try:
            mode = SearchMode(request.query_params.get("mode", "hybrid"))
        except ValueError:
            mode = SearchMode.HYBRID
        filter_expr = request.query_params.get("filter") or None
        rerank = request.query_params.get("rerank", "true").lower() != "false"
        results = await run(
            app.retrieval.search,
            collection,
            query,
            limit=limit,
            mode=mode,
            filter_expr=filter_expr,
            rerank=rerank,
        )
        return JSONResponse(
            {
                "collection": collection,
                "query": query,
                "requested_mode": mode.value,
                "effective_mode": effective_mode(mode, bool(getattr(getattr(app, "embedding", None), "supports_sparse", False)),
                                                 settings.store.backend == "sqlite" and settings.store.keyword_search),
                "count": len(results),
                "truncated": any(r.truncated for r in results),
                "results": [r.model_dump(mode="json") for r in results],
            }
        )

    async def report_api(request: Request) -> Response:
        try:
            if request.method == "GET":
                params = request.query_params
                collection = params.get("collection", "default")
                if request.url.path == "/api/report-search":
                    result = await run(app.reports.search, collection, params.get("q", ""),
                                       report_ids=params.getlist("report_id") or None,
                                       limit=int(params.get("limit", "5")),
                                       mode=params.get("mode", "hybrid"),
                                       rerank=params.get("rerank", "true").lower() != "false")
                else:
                    result = await run(app.reports.list_reports, collection,
                                       **{k: params.get(k) for k in ("entity", "fiscal_year", "report_type")})
            else:
                body = await request.json()
                if not isinstance(body, dict):
                    raise ValueError("Expected an object")
                collection = body.get("collection", "default")
                if request.method == "PATCH":
                    result = await run(app.reports.update_report, collection,
                                       request.path_params["report_id"], body.get("metadata", {}))
                else:
                    roots = [Path(p).resolve() for p in settings.indexing.allowed_roots] or [settings.data_dir.resolve()]
                    result = await run(app.pipeline.refresh_reports, collection, allowed_roots=roots)
            return JSONResponse(result)
        except (ValueError, TypeError) as exc:
            return json_error(str(exc))

    async def no_store(request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    routes = [
        Route("/", index),
        Route("/api/health", health),
        Route("/api/capabilities", capabilities),
        Route("/api/collections", collections, methods=["GET"]),
        Route("/api/collections", create_collection, methods=["POST"]),
        Route("/api/collections/{name}/stats", collection_stats),
        Route("/api/collections/{name}", describe_collection, methods=["PATCH"]),
        Route("/api/collections/{name}", delete_collection, methods=["DELETE"]),
        Route("/api/upload", upload, methods=["POST"]),
        Route("/api/index", index_path, methods=["POST"]),
        Route("/api/reindex", reindex, methods=["POST"]),
        Route("/api/tasks", task_list, methods=["GET"]),
        Route("/api/tasks/{task_id}", task_status),
        Route("/api/tasks/{task_id}/retry", retry_failed, methods=["POST"]),
        Route("/api/search", search),
        Route("/api/reports", report_api),
        Route("/api/reports/refresh", report_api, methods=["POST"]),
        Route("/api/reports/{report_id}", report_api, methods=["PATCH"]),
        Route("/api/report-search", report_api),
        Route("/api/context", read_context),
    ]
    starlette_app = Starlette(
        routes=routes,
        middleware=[
            Middleware(HostGuard, allowed_hosts=settings.server.allowed_hosts),
            Middleware(BaseHTTPMiddleware, dispatch=no_store),
        ],
    )
    starlette_app.state.tasks = tasks
    return starlette_app


def start_ui_server(starlette_app: Starlette, settings: Settings) -> threading.Thread:
    config = uvicorn.Config(
        starlette_app,
        host=settings.ui.host,
        port=settings.ui.port,
        log_level="warning",
        access_log=False,
    )
    server = uvicorn.Server(config)

    def _serve() -> None:
        try:
            server.run()
        except Exception:  # noqa: BLE001
            logger.exception("Web UI server stopped unexpectedly")

    thread = threading.Thread(target=_serve, name="knowmcp-ui", daemon=True)
    thread.start()
    logger.info(
        "Web UI on http://%s:%s", settings.ui.host, settings.ui.port
    )
    return thread


INDEX_HTML = """<!doctype html>
<html lang="zh">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>KnowMCP 控制台</title>
<style>
  :root { color-scheme: light dark; --bd: #8884; --accent: #2f6feb; }
  * { box-sizing: border-box; }
  body { margin: 0; font: 14px/1.5 system-ui, "Segoe UI", "Microsoft YaHei", sans-serif; background: Canvas; color: CanvasText; }
  header { display: flex; align-items: center; gap: 12px; padding: 14px 20px; border-bottom: 1px solid var(--bd); position: sticky; top: 0; background: Canvas; }
  header h1 { font-size: 17px; margin: 0; }
  main { max-width: 960px; margin: 0 auto; padding: 16px; display: grid; gap: 16px; }
  .card { border: 1px solid var(--bd); border-radius: 10px; padding: 14px 16px; }
  .card h2 { font-size: 14px; margin: 0 0 12px; text-transform: uppercase; letter-spacing: .05em; opacity: .7; }
  .row { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; margin-bottom: 10px; }
  input, select, button { font: inherit; padding: 6px 10px; border-radius: 7px; border: 1px solid var(--bd); background: Canvas; color: CanvasText; }
  input { min-width: 160px; }
  button { cursor: pointer; }
  button.primary { background: var(--accent); color: #fff; border-color: transparent; }
  button.ghost { opacity: .8; }
  button.danger { color: #d33; border-color: #d335; }
  .badge { margin-left: auto; font-size: 12px; padding: 3px 10px; border-radius: 999px; border: 1px solid var(--bd); }
  .badge.ok { color: #1a7f37; border-color: #1a7f3755; }
  .badge.bad { color: #d33; border-color: #d33555; }
  .qbadge { display: inline-block; margin-left: 6px; font-size: 11px; padding: 1px 8px; border-radius: 999px; border: 1px solid #d9822b88; color: #b26a00; vertical-align: 1px; cursor: help; }
  .qbadge.bad { border-color: #d3355588; color: #d33; }
  table { width: 100%; border-collapse: collapse; font-size: 13px; }
  th, td { text-align: left; padding: 7px 6px; border-bottom: 1px solid var(--bd); }
  th { font-weight: 600; opacity: .65; }
  .drop { border: 1.5px dashed var(--bd); border-radius: 12px; padding: 22px 18px; text-align: center; opacity: .9; transition: .15s; }
  .drop.over { border-color: var(--accent); background: rgba(47,111,235,.08); opacity: 1; }
  .drop svg { width: 34px; height: 34px; opacity: .55; }
  .drop-title { font-weight: 600; margin: 8px 0 2px; }
  .drop-sub { font-size: 12px; opacity: .6; margin-bottom: 12px; }
  .row.center { justify-content: center; }
  .staging { margin-top: 12px; border: 1px solid var(--bd); border-radius: 10px; overflow: hidden; }
  .staging-head { display: flex; align-items: center; gap: 10px; padding: 8px 12px; border-bottom: 1px solid var(--bd); }
  .spacer { flex: 1; }
  .filelist { list-style: none; margin: 0; padding: 0; max-height: 220px; overflow: auto; }
  .file-row { display: flex; align-items: center; gap: 10px; padding: 6px 12px; border-bottom: 1px dashed var(--bd); font-size: 13px; }
  .file-row:last-child { border-bottom: none; }
  .file-row .fname { flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .link { color: var(--accent); cursor: pointer; text-decoration: underline; }
  .task { display: flex; gap: 10px; align-items: center; font-size: 13px; padding: 6px 0; border-bottom: 1px dashed var(--bd); flex-wrap: wrap; }
  .task .st { font-size: 11px; padding: 2px 8px; border-radius: 999px; border: 1px solid var(--bd); flex: none; }
  .task .tlabel { flex: 1 1 40%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .st.done { color: #1a7f37; border-color: #1a7f3755; }
  .st.error { color: #d33; border-color: #d33555; }
  .bar { flex: 1 1 100%; height: 6px; border-radius: 999px; background: var(--bd); overflow: hidden; }
  .bar > i { display: block; height: 100%; width: 0; background: var(--accent); transition: width .3s; }
  .res { border: 1px solid var(--bd); border-radius: 8px; padding: 10px 12px; margin-bottom: 8px; }
  .res .meta { font-size: 12px; opacity: .65; margin-bottom: 4px; word-break: break-all; }
  .res pre { white-space: pre-wrap; margin: 0; font: inherit; }
  .muted { opacity: .6; font-size: 12px; }
  .error { color: #d33; }
  button:disabled { opacity: .5; cursor: not-allowed; }
  :focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
  .table-wrap { overflow-x: auto; }
  .col-name { display: grid; gap: 2px; }
  details summary { cursor: pointer; opacity: .75; font-size: 12px; }
  details > pre { margin: 6px 0 0; white-space: pre-wrap; font: inherit; }
  .row.end { justify-content: flex-end; }
  .task.running { background: rgba(47,111,235,.06); border-radius: 6px; }
  .toasts { position: fixed; right: 16px; bottom: 16px; z-index: 50; display: grid; gap: 8px; max-width: min(360px, 90vw); }
  .toast { display: flex; gap: 8px; align-items: flex-start; padding: 10px 12px; border: 1px solid var(--bd); border-radius: 8px; background: Canvas; color: CanvasText; box-shadow: 0 6px 20px #0003; font-size: 13px; }
  .toast.ok { border-color: #1a7f3755; }
  .toast.error { border-color: #d33555; }
  .toast .x { margin-left: auto; border: none; background: none; color: inherit; cursor: pointer; opacity: .6; padding: 0 2px; }
  dialog#modal { border: 1px solid var(--bd); border-radius: 12px; padding: 0; width: min(460px, 92vw); background: Canvas; color: CanvasText; }
  dialog#modal::backdrop { background: #0005; }
  #modalForm { display: grid; gap: 10px; padding: 16px; }
  #modalForm h3 { margin: 0; font-size: 15px; }
  #modalInput { width: 100%; resize: vertical; }
  button.primary.danger { background: #d33; }
</style>
</head>
<body>
<header>
  <h1>KnowMCP 控制台</h1>
  <div id="health" class="badge" role="status" aria-live="polite">连接中…</div>
</header>
<main>
  <section class="card">
    <h2>集合</h2>
    <div class="row">
      <input id="newColl" placeholder="新集合名" aria-label="新集合名">
      <input id="newDescription" placeholder="资料范围，例如：408 四门课程讲义" aria-label="资料范围" maxlength="2000">
      <button class="primary" onclick="createColl(this)">创建</button>
      <button class="ghost" onclick="loadCollections({force:true})">刷新</button>
    </div>
    <div class="table-wrap">
      <table>
        <thead><tr><th>名称</th><th>文件</th><th>分块</th><th>向量</th><th></th></tr></thead>
        <tbody id="collBody"><tr><td colspan="5" class="muted">加载中…</td></tr></tbody>
      </table>
    </div>
  </section>

  <section class="card">
    <h2>上传资料</h2>
    <div class="row">
      <label>目标集合</label>
      <select id="upColl" onchange="toggleNewColl()"></select>
      <input id="upNewColl" placeholder="新集合名" hidden>
      <span class="muted">不存在会自动创建</span>
    </div>
    <div id="drop" class="drop">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">
        <path d="M12 16V4m0 0L8 8m4-4 4 4"/><path d="M4 16v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2"/>
      </svg>
      <div class="drop-title">拖拽文件 / 文件夹到此处</div>
      <div class="drop-sub">支持 Markdown、PDF、Word(.docx)、PPT(.pptx)、图片(OCR)、代码、HTML 等；可多选、可拖入整个文件夹</div>
      <div class="row center">
        <button class="primary" type="button" onclick="fileInput.click()">选择文件</button>
        <button class="ghost" type="button" onclick="dirInput.click()">选择文件夹</button>
      </div>
      <input type="file" id="fileInput" multiple hidden>
      <input type="file" id="dirInput" webkitdirectory hidden>
    </div>

    <div id="staging" class="staging" hidden>
      <div class="staging-head">
        <span id="stagingInfo" class="muted"></span>
        <span class="spacer"></span>
        <button class="ghost" type="button" onclick="clearStaging()">清空</button>
        <button class="primary" type="button" id="startUpload" onclick="startUpload()">开始上传</button>
      </div>
      <ul id="stagingList" class="filelist"></ul>
    </div>

    <div id="tasks"></div>

    <h2 style="margin-top:14px">后台索引任务</h2>
    <div id="srvTasks" aria-live="polite"><span class="muted">加载中…</span></div>
  </section>

  <section class="card">
    <h2>检索测试</h2>
    <div class="row">
      <select id="qColl" aria-label="目标集合"></select>
      <input id="qText" placeholder="查询内容" style="flex:1" aria-label="查询内容">
      <select id="qMode"><option value="hybrid">hybrid</option><option value="dense">dense</option><option value="sparse">sparse</option></select>
      <button class="primary" id="searchBtn" onclick="doSearch(this)">搜索</button>
      <label><input type="checkbox" id="qReportMode">报告检索</label>
      <select id="qReport" aria-label="选择报告"><option value="">自动判断报告范围</option></select>
      <button onclick="loadReports(true)">刷新报告目录</button>
      <button class="ghost" onclick="clearResults()">清空</button>
    </div>
    <div id="results" aria-live="polite"></div>
  </section>
</main>
<div id="toasts" class="toasts" aria-live="assertive"></div>
<dialog id="modal">
  <form method="dialog" id="modalForm">
    <h3 id="modalTitle"></h3>
    <p id="modalMsg" class="muted"></p>
    <textarea id="modalInput" rows="3" maxlength="2000" hidden></textarea>
    <div class="row end">
      <button value="cancel" class="ghost" type="submit">取消</button>
      <button id="modalOk" value="ok" class="primary" type="submit">确定</button>
    </div>
  </form>
</dialog>
<script>
const $ = (id) => document.getElementById(id);

async function api(path, opts) {
  const res = await fetch(path, Object.assign({ cache: "no-store" }, opts));
  const text = await res.text();
  let data;
  try { data = JSON.parse(text); } catch (e) { data = text; }
  if (!res.ok) throw new Error((data && data.error) || (res.status + " " + text));
  return data;
}

function esc(s) {
  return String(s == null ? "" : s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
}

function toast(message, kind = "info", ttl = 5000) {
  const box = $("toasts");
  if (!box) return;
  const node = document.createElement("div");
  node.className = "toast " + (kind === "error" ? "error" : kind === "ok" ? "ok" : "");
  const text = document.createElement("span");
  text.textContent = message;
  const close = document.createElement("button");
  close.className = "x"; close.type = "button"; close.textContent = "×";
  close.onclick = () => node.remove();
  node.append(text, close);
  box.appendChild(node);
  if (ttl) setTimeout(() => node.remove(), ttl);
}

async function withBusy(button, work) {
  if (!button) return work();
  const previous = button.disabled;
  button.disabled = true;
  try { return await work(); } finally { button.disabled = previous; }
}

function openDialog({ title, message, input = false, value = "", confirmText = "确定", danger = false }) {
  return new Promise((resolve) => {
    const dialog = $("modal");
    dialog.returnValue = "";
    $("modalTitle").textContent = title;
    $("modalMsg").textContent = message || "";
    $("modalMsg").hidden = !message;
    const field = $("modalInput");
    field.hidden = !input;
    if (input) field.value = value;
    const ok = $("modalOk");
    ok.textContent = confirmText;
    ok.className = "primary" + (danger ? " danger" : "");
    const onClose = () => {
      dialog.removeEventListener("close", onClose);
      resolve(dialog.returnValue === "ok" ? (input ? field.value : true) : null);
    };
    dialog.addEventListener("close", onClose);
    dialog.showModal();
    if (input) field.focus();
  });
}

async function loadHealth() {
  const badge = $("health");
  try {
    const h = await api("/api/health");
    const e = h.embedding || {};
    const vs = h.vectorstore || {};
    const ready = !!h.retrieval_ready;
    badge.className = "badge " + (h.status === "ok" && ready ? "ok" : "bad");
    badge.textContent = (ready ? "模型已就绪" : "模型未就绪") + " · 存储 " + (vs.status || "?") + " · " + (e.backend || e.provider || "?");
    badge.title = ready ? "检索模型已加载，可正常检索" : "模型尚未就绪：检查模型缓存或等待加载";
    const sparse = !!e.supports_sparse;
    const keyword = !!vs.keyword_search;
    const select = $("qMode");
    for (const option of select.options) {
      if (option.value === "sparse") option.disabled = !sparse;
      if (option.value === "hybrid") option.textContent = sparse || keyword ? "语义 + 关键词" : "语义检索（hybrid 暂按 dense 执行）";
      if (option.value === "dense") option.textContent = "语义检索";
    }
    if (!sparse && select.value === "sparse") select.value = "dense";
  } catch (err) {
    badge.className = "badge bad";
    badge.textContent = "服务不可用";
    badge.title = err.message || "";
  }
}

let currentCols = [];
let collectionsSignature = "";
let lastNamesSignature = "";

function renderCollections(cols) {
  currentCols = cols;
  const body = $("collBody");
  body.innerHTML = cols.length
    ? cols.map((c) => {
        const synced = Math.max(0, ...(c.sync_sources || []).map((s) => s.last_sync_at || 0));
        const types = (c.content_types || []).join("、");
        const meta = [
          c.description || "尚未填写资料范围",
          types ? "类型 " + types : "",
          synced ? "最近同步 " + new Date(synced * 1000).toLocaleString() : "",
        ].filter(Boolean).map((line) => `<div class="muted">${esc(line)}</div>`).join("");
        return `<tr><td><div class="col-name"><span>${esc(c.collection)}</span>${meta}</div></td>
          <td>${c.files}</td><td>${c.chunks}</td><td>${c.vectors}</td>
          <td><button type="button" data-describe="${esc(c.collection)}">编辑描述</button>
          <button type="button" class="danger" data-delete="${esc(c.collection)}">删除</button></td></tr>`;
      }).join("")
    : `<tr><td colspan="5" class="muted">暂无集合，可在上方创建后上传资料</td></tr>`;
  body.querySelectorAll("[data-describe]").forEach((b) => b.onclick = () => describeColl(b.dataset.describe));
  body.querySelectorAll("[data-delete]").forEach((b) => b.onclick = () => deleteColl(b.dataset.delete));
}

async function loadCollections(opts = {}) {
  try {
    const cols = await api("/api/collections");
    const signature = JSON.stringify(cols.map((c) => [
      c.collection, c.files, c.chunks, c.vectors, c.description || "",
      (c.content_types || []).join(","),
      Math.max(0, ...(c.sync_sources || []).map((s) => s.last_sync_at || 0)),
    ]));
    if (opts.force || signature !== collectionsSignature) {
      collectionsSignature = signature;
      renderCollections(cols);
    }
    const names = cols.map((c) => c.collection);
    const namesSignature = names.join("\u0001");
    if (opts.force || namesSignature !== lastNamesSignature) {
      lastNamesSignature = namesSignature;
      fillSelect($("upColl"), names, true);
      fillSelect($("qColl"), names, false);
      $("qReport").value = "";
      await loadReports();
    }
  } catch (err) {
    $("collBody").innerHTML = `<tr><td colspan="5" class="error">${esc(err.message)}</td></tr>`;
  }
}

async function describeColl(name) {
  const current = (currentCols.find((c) => c.collection === name) || {}).description || "";
  const description = await openDialog({
    title: "编辑知识库资料范围",
    message: "告诉使用者该集合覆盖哪些资料，便于判断检索范围（最多 2000 字符）。",
    input: true, value: current, confirmText: "保存",
  });
  if (description === null) return;
  try {
    await api("/api/collections/" + encodeURIComponent(name), { method: "PATCH", headers: { "content-type": "application/json" }, body: JSON.stringify({ description }) });
    await loadCollections({ force: true });
    toast(`已更新「${name}」的描述`, "ok");
  } catch (err) { toast(err.message, "error"); }
}

function fillSelect(sel, names, withNew) {
  const prev = sel.value;
  sel.innerHTML = names.map((n) => `<option value="${esc(n)}">${esc(n)}</option>`).join("")
    + (withNew ? '<option value="__new__">＋ 新建集合…</option>' : "");
  if (names.includes(prev) || prev === "__new__") sel.value = prev;
  else if (names.length) sel.value = names[0];
}

function toggleNewColl() {
  const isNew = $("upColl").value === "__new__";
  $("upNewColl").hidden = !isNew;
  if (isNew) $("upNewColl").focus();
}

function targetCollection() {
  if ($("upColl").value === "__new__") return $("upNewColl").value.trim();
  return $("upColl").value;
}

async function createColl(button) {
  const name = $("newColl").value.trim();
  if (!name) { toast("请输入集合名", "error"); $("newColl").focus(); return; }
  await withBusy(button, async () => {
    try {
      await api("/api/collections", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ name, description: $("newDescription").value }) });
      $("newColl").value = "";
      $("newDescription").value = "";
      await loadCollections({ force: true });
      $("upColl").value = name;
      toggleNewColl();
      $("qColl").value = name;
      toast(`已创建集合「${name}」`, "ok");
      $("upColl").focus();
    } catch (err) { toast(err.message, "error"); }
  });
}

async function deleteColl(name) {
  const ok = await openDialog({ title: "删除集合", message: `确定删除集合「${name}」及其全部向量？此操作不可撤销。`, confirmText: "删除", danger: true });
  if (!ok) return;
  try {
    await api("/api/collections/" + encodeURIComponent(name), { method: "DELETE" });
    await loadCollections({ force: true });
    toast(`已删除「${name}」`, "ok");
  } catch (err) { toast(err.message, "error"); }
}

function humanDur(s) {
  if (s < 60) return Math.ceil(s) + " 秒";
  if (s < 3600) return Math.round(s / 60) + " 分";
  return (s / 3600).toFixed(1) + " 小时";
}

function etaText(t) {
  const p = t.progress || {};
  if (!t.started_at || !p.processed || !p.total || p.processed >= p.total) return "";
  const elapsed = Date.now() / 1000 - t.started_at;
  if (elapsed <= 0) return "";
  const rate = p.processed / elapsed;
  if (rate <= 0) return "";
  const remain = (p.total - p.processed) / rate;
  return remain < 1 ? " · 即将完成" : " · 预计剩余 " + humanDur(remain);
}

const retriedTasks = new Set();
let lastTaskSignature = "";

function taskStatus(t) {
  if (t.status === "done") {
    if (t.outcome === "partial_success") return { text: "部分失败", cls: "error" };
    if (t.outcome === "failed") return { text: "失败", cls: "error" };
    return { text: "完成", cls: "done" };
  }
  const text = { queued: "排队", running: "运行中", error: "失败", interrupted: "已中断" }[t.status] || t.status;
  return { text, cls: t.status === "error" || t.status === "interrupted" ? "error" : "" };
}

function taskRow(t) {
  const row = document.createElement("div");
  row.className = "task" + (t.status === "running" ? " running" : "");
  const st = document.createElement("span"); st.className = "st";
  const label = document.createElement("span"); label.className = "tlabel"; label.textContent = t.label || t.id;
  const msg = document.createElement("span"); msg.className = "muted";
  const bar = document.createElement("div"); bar.className = "bar";
  const fill = document.createElement("i"); bar.appendChild(fill);
  row.append(st, label, msg, bar);
  const status = taskStatus(t);
  st.textContent = status.text;
  st.className = "st " + status.cls;

  const p = t.progress || {};
  if (t.status === "running" || t.status === "queued") {
    const phase = { parse: "解析", ocr: "OCR 重识别", embed: "索引" }[p.phase] || p.phase || "准备中";
    if (p.total) {
      msg.textContent = `${phase}阶段 ${p.processed}/${p.total} · 本阶段 ${p.percent}%${etaText(t)}`;
      fill.style.width = Math.min(100, p.percent || 0) + "%";
    } else { msg.textContent = phase; }
  } else if (t.status === "done") {
    const r = t.result || {};
    const s = t.user_summary;
    if (s) {
      msg.textContent = `已入库 ${s.indexed} · 跳过 ${s.skipped} · 去重 ${s.deduped} · 失败 ${s.failed}` + (s.error_count ? ` · ${s.error_count} 条处理错误/警告` : "");
    } else if (r.files_indexed !== undefined) {
      msg.textContent = `索引 ${r.files_indexed} 文件 / ${r.chunks_written} 分块`;
    } else if (r.sources !== undefined) {
      msg.textContent = `同步对账：${r.sources} 个来源 · ${r.elapsed_seconds ?? 0}s`;
    } else if (r.chunks_written !== undefined) {
      msg.textContent = `写入 ${r.chunks_written} 分块`;
    } else {
      msg.textContent = "完成";
    }
    const lowq = (r.low_quality_files || []).length;
    if (lowq) msg.textContent += ` · ⚠ ${lowq} 个低质量`;
    fill.style.width = "100%"; bar.style.background = "#1a7f3733";
  } else if (t.status === "error" || t.status === "interrupted") {
    msg.textContent = t.error || "失败"; fill.style.width = "100%"; bar.style.background = "#d3355333";
  }

  const issues = (t.result && t.result.failed_files) || [];
  const skipped = (t.result && t.result.skipped_files) || [];
  const problems = issues.concat(skipped);
  if (problems.length) {
    const details = document.createElement("details");
    const summary = document.createElement("summary");
    summary.textContent = `查看 ${problems.length} 个失败/跳过文件`;
    const pre = document.createElement("pre");
    pre.textContent = problems.map((i) => `${i.source_path}：${i.message}${i.hint ? "。" + i.hint : ""}`).join("\\n");
    details.append(summary, pre); row.appendChild(details);
  }
  const errors = (t.summary && t.summary.errors) || [];
  if (errors.length) {
    const details = document.createElement("details");
    const summary = document.createElement("summary");
    summary.textContent = `查看 ${errors.length} 条处理错误/警告`;
    const pre = document.createElement("pre");
    pre.textContent = errors.join("\\n");
    details.append(summary, pre); row.appendChild(details);
  }
  if (issues.some((i) => i.retryable) || (t.user_summary && t.user_summary.retry_available)) {
    const retry = document.createElement("button");
    retry.type = "button";
    retry.textContent = retriedTasks.has(t.id) ? "已提交重试" : "重试失败文件";
    retry.disabled = retriedTasks.has(t.id);
    retry.onclick = async () => {
      retriedTasks.add(t.id);
      retry.disabled = true; retry.textContent = "已提交重试";
      try {
        await api("/api/tasks/" + encodeURIComponent(t.id) + "/retry", { method: "POST" });
        toast("已提交重试任务", "ok");
        await refreshServerTasks(true);
      } catch (err) {
        retriedTasks.delete(t.id); retry.disabled = false; retry.textContent = "重试失败文件";
        toast(err.message, "error");
      }
    };
    row.appendChild(retry);
  }
  if (t.recovery && t.recovery.hint) msg.textContent += "。" + t.recovery.hint;
  if (t.outcome === "failed" || t.outcome === "partial_success") bar.style.background = "#d3355333";
  return row;
}

function renderServerTasks(list) {
  const box = $("srvTasks");
  box.dataset.loaded = "1";
  if (!list.length) { box.innerHTML = '<span class="muted">暂无</span>'; return; }
  const order = { running: 0, queued: 1, done: 2, error: 2, interrupted: 2 };
  list.sort((a, b) => (order[a.status] ?? 3) - (order[b.status] ?? 3) || (b.created_at || 0) - (a.created_at || 0));
  box.innerHTML = "";
  for (const t of list) box.appendChild(taskRow(t));
}

async function refreshServerTasks(force = false) {
  const box = $("srvTasks");
  if (document.hidden && !force) return;
  try {
    const list = await api("/api/tasks?limit=20");
    const signature = list.map((t) => [
      t.id, t.status, t.outcome || "",
      (t.progress && t.progress.processed) || 0, (t.progress && t.progress.percent) || 0,
      t.error || "", t.finished_at || 0, (t.result && t.result.files_indexed) || 0,
    ].join(":")).join("|");
    if (!force && signature === lastTaskSignature) return;
    lastTaskSignature = signature;
    renderServerTasks(list);
  } catch (err) {
    if (!box.dataset.loaded) box.innerHTML = '<span class="muted">无法获取任务</span>';
  }
}

let staged = [];

function humanSize(n) {
  if (n < 1024) return n + " B";
  if (n < 1048576) return (n / 1024).toFixed(1) + " KB";
  return (n / 1048576).toFixed(1) + " MB";
}

let caps = null;

async function loadCapabilities() {
  try { caps = await api("/api/capabilities"); } catch (_) { caps = null; }
}

function ignoredPath(rel) {
  return !!caps && rel.split("/").slice(0, -1).some((p) => caps.ignored_dirs.includes(p));
}

function rejectReason(it) {
  if (!caps) return null;
  const dot = it.file.name.lastIndexOf(".");
  const ext = dot >= 0 ? it.file.name.slice(dot).toLowerCase() : "";
  if (ext && caps.blocked_extensions.includes(ext)) return "不支持的文件类型 " + ext + "，请转换为 PDF/Word/Excel/文本等格式";
  if (it.file.size === 0) return "空文件";
  if (it.file.size > caps.max_file_bytes) return "超过大小上限 " + humanSize(caps.max_file_bytes) + "，请拆分后再上传";
  return null;
}

function addToStaging(items) {
  if (!items || !items.length) return;
  const seen = new Set(staged.map((x) => x.rel + "|" + x.file.size));
  const rejected = [];
  let ignored = 0, overLimit = 0;
  const limit = caps ? caps.max_scan_files : 0;
  for (const it of items) {
    if (ignoredPath(it.rel)) { ignored++; continue; }
    const reason = rejectReason(it);
    if (reason) { rejected.push([it.rel, reason]); continue; }
    const key = it.rel + "|" + it.file.size;
    if (seen.has(key)) continue;
    if (limit && staged.length >= limit) { overLimit++; continue; }
    seen.add(key); staged.push(it);
  }
  rejected.slice(0, 5).forEach(([rel, reason]) => addErrorRow(rel, reason));
  if (rejected.length > 5) addErrorRow("另有 " + (rejected.length - 5) + " 个文件", "同样被拒绝（格式不支持/为空/过大）");
  const notes = [];
  if (rejected.length) notes.push(rejected.length + " 个文件被拒绝");
  if (ignored) notes.push(ignored + " 个来自 .git/node_modules 等目录的文件已忽略");
  if (overLimit) notes.push(overLimit + " 个文件超过单次上限 " + limit + "，请分批上传");
  if (notes.length) toast(notes.join("；"), "error", 8000);
  renderStaging();
}

function renderStaging() {
  $("staging").hidden = staged.length === 0;
  $("stagingInfo").textContent = `已选择 ${staged.length} 个文件（待上传）`;
  $("stagingList").innerHTML = staged.map((x, i) => `
    <li class="file-row">
      <span class="fname" title="${esc(x.rel)}">${esc(x.rel)}</span>
      <span class="muted">${humanSize(x.file.size)}</span>
      <button class="danger ghost" type="button" onclick="removeStaged(${i})">移除</button>
    </li>`).join("");
}

function removeStaged(i) { staged.splice(i, 1); renderStaging(); }
function clearStaging() { staged = []; renderStaging(); }

function filesFromInput(fileList) {
  return Array.from(fileList || []).map((f) => ({ file: f, rel: f.webkitRelativePath || f.name }));
}

async function walkEntry(entry, prefix, out) {
  // Stop early on huge folders / skip junk dirs instead of reading them all.
  const cap = caps ? caps.max_scan_files * 2 : 20000;
  if (out.length >= cap) { out.truncated = true; return; }
  if (entry.isDirectory && caps && caps.ignored_dirs.includes(entry.name)) return;
  if (entry.isFile) {
    const file = await new Promise((res, rej) => entry.file(res, rej));
    out.push({ file, rel: prefix + file.name });
  } else if (entry.isDirectory) {
    const reader = entry.createReader();
    let batch;
    do {
      batch = await new Promise((res, rej) => reader.readEntries(res, rej));
      for (const e of batch) await walkEntry(e, prefix + entry.name + "/", out);
    } while (batch.length);
  }
}

async function dropEntries(dt) {
  const items = dt && dt.items ? Array.from(dt.items) : [];
  const entries = items.map((it) => it.webkitGetAsEntry && it.webkitGetAsEntry()).filter(Boolean);
  if (!entries.length) return filesFromInput(dt ? dt.files : []);
  const out = [];
  for (const e of entries) await walkEntry(e, "", out);
  if (out.truncated) toast("文件夹内文件过多，只读取了前 " + out.length + " 个；请分批上传子文件夹", "error", 8000);
  return out;
}

function addErrorRow(label, msg) {
  const row = document.createElement("div");
  row.className = "task";
  row.innerHTML = `<span class="st error">失败</span><span>${esc(label)}</span><span class="muted">${esc(msg)}</span>`;
  $("tasks").prepend(row);
}

function addProgressRow(text) {
  const row = document.createElement("div");
  row.className = "task";
  row.innerHTML = `<span class="st">上传</span><span class="msg"></span>`;
  row.querySelector(".msg").textContent = text;
  $("tasks").prepend(row);
  return row;
}
function setProgress(row, text) {
  const msg = row.querySelector(".msg");
  if (msg) msg.textContent = text;
}
function finishProgress(row, ok) {
  const st = row.querySelector(".st");
  if (st) { st.textContent = ok ? "完成" : "失败"; st.className = "st " + (ok ? "done" : "error"); }
}

async function startUpload() {
  const collection = targetCollection();
  if (!collection) { toast("请先选择或输入目标集合", "error"); $("upColl").focus(); return; }
  if (!staged.length) { toast("请先添加要上传的文件", "error"); return; }
  const list = staged.slice();
  clearStaging();
  const btn = $("startUpload");
  btn.disabled = true;
  const row = addProgressRow(`上传中 0/${list.length} …`);
  let done = 0, fail = 0, submitted = false;
  // 1) 逐个上传（仅落盘，不逐个建索引）
  for (const item of list) {
    const url = "/api/upload?collection=" + encodeURIComponent(collection)
      + "&index=0"
      + "&name=" + encodeURIComponent(item.file.name)
      + "&path=" + encodeURIComponent(item.rel);
    try {
      await api(url, { method: "POST", headers: { "content-type": "application/octet-stream" }, body: item.file });
    } catch (err) {
      fail++;
      addErrorRow(item.rel, err.message);
    }
    done++;
    setProgress(row, `上传中 ${done}/${list.length} …` + (fail ? `（${fail} 失败）` : ""));
  }
  // 2) 上传完成后，对整个集合目录做一次批量索引（后台任务，见「后台索引任务」）
  if (done - fail > 0) {
    setProgress(row, `已上传 ${done - fail} 个文件，正在提交批量建索引…`);
    try {
      const job = await api("/api/reindex", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ collection }) });
      submitted = true;
      await refreshServerTasks(true);
      row.querySelector(".st").textContent = "已上传";
      setProgress(row, `已上传 ${done - fail} 个文件${fail ? `，${fail} 个上传失败` : ""}；正在建立索引（任务 ${job.task_id}），处理结束前不能视为全部入库。`);
    } catch (err) {
      addErrorRow(collection, err.message);
      finishProgress(row, false);
    }
  } else {
    finishProgress(row, false);
  }
  btn.disabled = false;
  await loadCollections({ force: true });
  if (submitted) toast(`已上传 ${done - fail} 个文件，后台正在建立索引`, "ok");
  else if (done - fail === 0) toast("所有文件上传失败", "error");
  else toast(`已上传 ${done - fail} 个文件，但批量索引提交失败`, "error");
}

async function loadReports(refresh = false) {
  const collection = $("qColl").value;
  if (!collection) return;
  try {
    if (refresh) {
      const result = await api("/api/reports/refresh", {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({collection})});
      if (result.errors.length) toast("部分报告无法更新，请检查文件访问权限或重新索引", "error");
    }
    const data = await api("/api/reports?collection=" + encodeURIComponent(collection));
    if ($("qColl").value !== collection) return;
    const previous = $("qReport").value;
    $("qReport").innerHTML = '<option value="">自动判断报告范围</option>' + data.reports.map(r =>
      `<option value="${esc(r.report_id)}">${esc(r.entity || "公司待确认")} · ${esc(r.fiscal_year || "财年待确认")} · ${esc(r.report_type)} · ${esc(r.source_path.split(/[\\/]/).pop())}</option>`).join("");
    if (data.reports.some(r => r.report_id === previous)) $("qReport").value = previous;
  } catch (err) { toast(err.message, "error"); }
}

async function doSearch(button) {
  const collection = $("qColl").value;
  const q = $("qText").value.trim();
  if (!q) { $("qText").focus(); return; }
  $("results").innerHTML = '<div class="muted">检索中…</div>';
  await withBusy(button, async () => {
    try {
      const reportMode = $("qReportMode").checked;
      const url = (reportMode ? "/api/report-search?collection=" : "/api/search?collection=") + encodeURIComponent(collection)
        + "&q=" + encodeURIComponent(q)
        + "&mode=" + encodeURIComponent($("qMode").value)
        + "&limit=5" + (reportMode && $("qReport").value ? "&report_id=" + encodeURIComponent($("qReport").value) : "");
      const data = await api(url);
      if (data.scope && data.scope.action !== "search") {
        await loadReports();
        $("results").innerHTML = `<div class="muted">请在目录中确认公司、财年及报告类型，再选择报告检索。状态：${esc(data.scope.action)}。${esc(data.scope.reason)}</div>`;
        return;
      }
      renderResults(data);
    } catch (err) {
      $("results").innerHTML = `<div class="error">${esc(err.message)}</div>`;
    }
  });
}

function renderResults(data) {
  const scope = data.scope ? " · 报告范围：" + data.scope.candidates.map(r =>
    [r.entity || "公司待确认", r.fiscal_year || "财年待确认", r.report_type].join(" / ")).join("；") : "";
  const missing = data.reports_without_results?.length ? " · 部分选定报告未返回证据，不能据此完成跨报告比较" : "";
  const summary = `<div class="muted" style="margin-bottom:8px">共 ${data.count} 条 · 实际模式 ${esc(data.effective_mode || "")}${esc(scope)}${esc(missing)}${data.truncated ? " · 部分片段已截断" : ""}</div>`;
  if (!data.results.length) {
    $("results").innerHTML = summary + '<div class="muted">当前未找到足够证据，请调整问法或检查知识库资料范围。</div>';
    return;
  }
  $("results").innerHTML = summary + data.results.map((r) => `<div class="res">
      <div class="meta">${esc(citationText(r))}${qualityBadge(r)}${r.indexed_at ? " · 入库 " + esc(r.indexed_at) : ""}</div>
      <pre>${esc(r.text.slice(0, 600))}</pre>
      <details><summary>展开返回片段全文${r.truncated ? "（返回内容已截断）" : ""}</summary><pre>${esc(r.text)}</pre></details>
      <details><summary>检索详情</summary><span>实际模式 ${esc(data.effective_mode || r.matched_by)} · score ${Number(r.score).toFixed(3)}${r.rerank_score != null ? " · rerank " + Number(r.rerank_score).toFixed(3) : ""}${esc(regionText(r))}</span></details>
      <div class="row" style="margin:6px 0 0">
        <button type="button" data-copy>复制引用</button>
        <button type="button" data-context>读取相邻上下文</button>
      </div>
      <div class="context"></div>
      </div>`).join("");
  $("results").querySelectorAll(".res").forEach((row, index) => {
    const r = data.results[index];
    row.querySelector("[data-copy]").onclick = async () => {
      const btn = row.querySelector("[data-copy]");
      try { await navigator.clipboard.writeText(citationText(r)); btn.textContent = "已复制引用"; toast("已复制引用", "ok", 2000); }
      catch (_) { toast("无法访问剪贴板，请手动复制来源文字", "error"); }
    };
    row.querySelector("[data-context]").onclick = async () => {
      const target = row.querySelector(".context"); target.textContent = "正在读取上下文…";
      try {
        const context = await api("/api/context?collection=" + encodeURIComponent(r.collection) + "&chunk_id=" + encodeURIComponent(r.id));
        target.innerHTML = context.status === "not_found" ? "片段已更新或删除，请重新搜索。" : context.results.map((item) => `<div class="meta">${esc(citationText(item))}${qualityBadge(item)}</div><pre>${esc(item.text)}</pre>`).join("") + (context.truncated ? '<div class="muted">上下文达到字符预算，部分内容已截断。</div>' : "");
      } catch (err) { target.textContent = err.message; }
    };
  });
}

function clearResults() {
  $("results").innerHTML = "";
}

function labelText(value, limit) {
  if (!value) return "";
  const items = Array.isArray(value) ? value : [value];
  const shown = items.slice(0, limit).join(" / ");
  return items.length > limit ? shown + " …" : shown;
}

function tableQuality(result) {
  const loc = (result.citation && result.citation.location) || {};
  return loc.table_quality || null;
}

function regionText(result) {
  const loc = (result.citation && result.citation.location) || {};
  if (!loc.table_bbox) return "";
  const [x0, y0, x1, y1] = loc.table_bbox;
  const size = loc.image_size ? " / 原图 " + loc.image_size[0] + "×" + loc.image_size[1] : "";
  return " · 区域 " + Math.round(x0) + "," + Math.round(y0) + "–" + Math.round(x1) + "," + Math.round(y1) + size;
}

function qualityBadge(result) {
  const q = tableQuality(result);
  if (!q) return "";
  const why = (q.reasons || []).join(", ");
  if (q.status === "review") {
    return `<span class="qbadge" title="${esc("需要核对原始证据" + (why ? "：" + why : ""))}">表格需复核</span>`;
  }
  if (q.status === "abstain") {
    return `<span class="qbadge bad" title="${esc("解析不可靠，默认不返回 facts" + (why ? "：" + why : ""))}">表格不可用</span>`;
  }
  return "";
}

function citationText(result) {
  const citation = result.citation || {};
  const loc = citation.location || {};
  let position = loc.page != null ? `第 ${loc.page} 页` : loc.slide != null ? `第 ${loc.slide} 张幻灯片` : loc.start_line != null ? `第 ${loc.start_line}${loc.end_line != null && loc.end_line !== loc.start_line ? "–" + loc.end_line : ""} 行` : loc.heading || "";
  if (loc.sheet) position = `工作表 ${loc.sheet} · ` + position;
  if (loc.table_id) position = (position ? position + " · " : "") + "表格 " + loc.table_id;
  const rows = labelText(loc.row_labels, 3), cols = labelText(loc.col_labels, 3);
  if (rows) position += (position ? " · " : "") + "行 " + rows;
  if (cols) position += (position ? " · " : "") + "列 " + cols;
  return (citation.relative_path || result.relative_path) + (position ? " · " + position : "");
}

let dragDepth = 0;
$("fileInput").addEventListener("change", (e) => { addToStaging(filesFromInput(e.target.files)); e.target.value = ""; });
$("dirInput").addEventListener("change", (e) => { addToStaging(filesFromInput(e.target.files)); e.target.value = ""; });
$("drop").addEventListener("dragenter", (e) => { e.preventDefault(); dragDepth++; $("drop").classList.add("over"); });
$("drop").addEventListener("dragover", (e) => { e.preventDefault(); });
$("drop").addEventListener("dragleave", (e) => { e.preventDefault(); if (--dragDepth <= 0) { dragDepth = 0; $("drop").classList.remove("over"); } });
$("drop").addEventListener("drop", async (e) => {
  e.preventDefault(); dragDepth = 0; $("drop").classList.remove("over");
  addToStaging(await dropEntries(e.dataTransfer));
});
$("qText").addEventListener("keydown", (e) => { if (e.key === "Enter") doSearch($("searchBtn")); });
$("qColl").addEventListener("change", () => { $("qReport").value = ""; loadReports(); });
$("qReportMode").addEventListener("change", () => loadReports());
$("qReport").addEventListener("change", () => { $("qReportMode").checked = true; });
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) { loadCollections(); refreshServerTasks(true); }
});

loadHealth();
loadCapabilities();
loadCollections();
refreshServerTasks(true);
setInterval(() => { if (!document.hidden) loadCollections(); }, 5000);
setInterval(() => { if (!document.hidden) loadHealth(); }, 15000);
setInterval(refreshServerTasks, 2500);
</script>
</body>
</html>
"""
