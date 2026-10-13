from __future__ import annotations

import re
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
from .tasks import TaskManager, get_task_manager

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

    def json_error(message: str, status: int = 400) -> JSONResponse:
        return JSONResponse({"error": message}, status_code=status)

    async def index(request: Request) -> Response:
        return HTMLResponse(INDEX_HTML)

    async def health(request: Request) -> Response:
        return JSONResponse((await run(app.health)).model_dump(mode="json"))

    async def collections(request: Request) -> Response:
        names = await run(app.store.list_collections)

        def collect() -> list[dict]:
            return [app.pipeline.collection_stats(name) for name in names]

        return JSONResponse(await run(collect))

    async def create_collection(request: Request) -> Response:
        try:
            payload = await request.json()
            name = _safe_collection(payload.get("name", ""))
        except Exception as exc:  # noqa: BLE001
            return json_error(str(exc))
        recreate = bool(payload.get("recreate", False))
        await run(app.pipeline.ensure_collection, name, recreate=recreate)
        return JSONResponse({"collection": name, "created": True})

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
                        return json_error(f"文件超过上限 {max_bytes} 字节", status=413)
                    handle.write(chunk)
        except Exception as exc:  # noqa: BLE001
            temp.unlink(missing_ok=True)
            return json_error(f"写入失败: {exc}", status=500)
        if size == 0:
            temp.unlink(missing_ok=True)
            return json_error("空文件")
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
                ).model_dump(mode="json")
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
            ).model_dump(mode="json")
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
            ).model_dump(mode="json")
        )
        return JSONResponse({"collection": collection, "path": path, "task_id": task_id})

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
                "count": len(results),
                "truncated": any(r.truncated for r in results),
                "results": [r.model_dump(mode="json") for r in results],
            }
        )

    async def no_store(request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    routes = [
        Route("/", index),
        Route("/api/health", health),
        Route("/api/collections", collections, methods=["GET"]),
        Route("/api/collections", create_collection, methods=["POST"]),
        Route("/api/collections/{name}/stats", collection_stats),
        Route("/api/collections/{name}", delete_collection, methods=["DELETE"]),
        Route("/api/upload", upload, methods=["POST"]),
        Route("/api/index", index_path, methods=["POST"]),
        Route("/api/reindex", reindex, methods=["POST"]),
        Route("/api/tasks/{task_id}", task_status),
        Route("/api/search", search),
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
  .task { display: flex; gap: 10px; align-items: center; font-size: 13px; padding: 6px 0; border-bottom: 1px dashed var(--bd); }
  .task .st { font-size: 11px; padding: 2px 8px; border-radius: 999px; border: 1px solid var(--bd); }
  .st.done { color: #1a7f37; border-color: #1a7f3755; }
  .st.error { color: #d33; border-color: #d33555; }
  .res { border: 1px solid var(--bd); border-radius: 8px; padding: 10px 12px; margin-bottom: 8px; }
  .res .meta { font-size: 12px; opacity: .65; margin-bottom: 4px; word-break: break-all; }
  .res pre { white-space: pre-wrap; margin: 0; font: inherit; }
  .muted { opacity: .6; font-size: 12px; }
</style>
</head>
<body>
<header>
  <h1>KnowMCP 控制台</h1>
  <div id="health" class="badge">连接中…</div>
</header>
<main>
  <section class="card">
    <h2>集合</h2>
    <div class="row">
      <input id="newColl" placeholder="新集合名">
      <button class="primary" onclick="createColl()">创建</button>
      <button class="ghost" onclick="loadCollections()">刷新</button>
    </div>
    <table>
      <thead><tr><th>名称</th><th>文件</th><th>分块</th><th>向量</th><th></th></tr></thead>
      <tbody id="collBody"><tr><td colspan="5" class="muted">加载中…</td></tr></tbody>
    </table>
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
  </section>

  <section class="card">
    <h2>检索测试</h2>
    <div class="row">
      <select id="qColl"></select>
      <input id="qText" placeholder="查询内容" style="flex:1">
      <select id="qMode"><option>hybrid</option><option>dense</option><option>sparse</option></select>
      <button class="primary" onclick="doSearch()">搜索</button>
    </div>
    <div id="results"></div>
  </section>
</main>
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

async function loadHealth() {
  try {
    const h = await api("/api/health");
    const e = h.embedding || {};
    $("health").className = "badge " + (h.status === "ok" ? "ok" : "bad");
    $("health").textContent = `存储 ${h.vectorstore && h.vectorstore.status} · ${e.backend || e.provider} · sparse=${e.supports_sparse}`;
  } catch (err) {
    $("health").className = "badge bad";
    $("health").textContent = "服务不可用";
  }
}

async function loadCollections() {
  try {
    const cols = await api("/api/collections");
    $("collBody").innerHTML = cols.length
      ? cols.map((c) => `<tr><td>${esc(c.collection)}</td><td>${c.files}</td><td>${c.chunks}</td><td>${c.vectors}</td>
          <td><button class="danger" onclick="deleteColl('${esc(c.collection)}')">删除</button></td></tr>`).join("")
      : `<tr><td colspan="5" class="muted">暂无集合</td></tr>`;
    const names = cols.map((c) => c.collection);
    fillSelect($("upColl"), names, true);
    fillSelect($("qColl"), names, false);
  } catch (err) {
    $("collBody").innerHTML = `<tr><td colspan="5" class="error">${esc(err.message)}</td></tr>`;
  }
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

async function createColl() {
  const name = $("newColl").value.trim();
  if (!name) return;
  try {
    await api("/api/collections", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ name }) });
    $("newColl").value = "";
    await loadCollections();
    $("upColl").value = name;
    toggleNewColl();
    $("qColl").value = name;
  } catch (err) { alert(err.message); }
}

async function deleteColl(name) {
  if (!confirm(`删除集合「${name}」及其全部向量？`)) return;
  try {
    await api("/api/collections/" + encodeURIComponent(name), { method: "DELETE" });
    await loadCollections();
  } catch (err) { alert(err.message); }
}

function addTask(taskId, label) {
  const row = document.createElement("div");
  row.className = "task";
  row.id = "task-" + taskId;
  row.innerHTML = `<span class="st">排队</span><span>${esc(label)}</span><span class="muted" id="msg-${taskId}"></span>`;
  $("tasks").prepend(row);
  return row;
}

async function pollTask(taskId, label, onDone) {
  const row = $("task-" + taskId);
  try {
    const t = await api("/api/tasks/" + taskId);
    const st = row.querySelector(".st");
    st.textContent = { queued: "排队", running: "索引中", done: "完成", error: "失败" }[t.status] || t.status;
    st.className = "st " + (t.status === "done" ? "done" : t.status === "error" ? "error" : "");
    if (t.status === "running" && t.progress) {
      const p = t.progress;
      const phase = { parse: "解析", embed: "索引" }[p.phase] || "处理";
      const pct = p.percent != null ? ` · ${p.percent}%` : "";
      $("msg-" + taskId).textContent = `${phase} ${p.processed}/${p.total}${pct}`;
    }
    if (t.status === "done") {
      const r = t.result || {};
      const lowq = (r.low_quality_files || []).length;
      $("msg-" + taskId).textContent = `索引 ${r.files_indexed ?? 0} 个文件 / ${r.chunks_written ?? 0} 分块`
        + (lowq ? ` · ⚠ ${lowq} 个疑似乱码（可开 PDF OCR）` : "");
      if (onDone) onDone();
      return true;
    }
    if (t.status === "error") {
      $("msg-" + taskId).textContent = t.error || "失败";
      return true;
    }
  } catch (err) {
    $("msg-" + taskId).textContent = err.message;
    return true;
  }
  return false;
}

let staged = [];

function humanSize(n) {
  if (n < 1024) return n + " B";
  if (n < 1048576) return (n / 1024).toFixed(1) + " KB";
  return (n / 1048576).toFixed(1) + " MB";
}

function addToStaging(items) {
  if (!items || !items.length) return;
  const seen = new Set(staged.map((x) => x.rel + "|" + x.file.size));
  for (const it of items) {
    const key = it.rel + "|" + it.file.size;
    if (!seen.has(key)) { seen.add(key); staged.push(it); }
  }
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
  if (!collection) { alert("请先选择或输入目标集合"); return; }
  if (!staged.length) return;
  const list = staged.slice();
  clearStaging();
  const btn = $("startUpload");
  btn.disabled = true;
  const row = addProgressRow(`上传中 0/${list.length} …`);
  let done = 0, fail = 0;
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
  // 2) 上传完成后，对整个集合目录做一次批量索引
  if (done - fail > 0) {
    setProgress(row, `已上传 ${done - fail} 个文件，正在批量建索引…`);
    try {
      const res = await api("/api/reindex", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ collection }) });
      addTask(res.task_id, collection + " / 批量索引");
      while (true) {
        const finished = await pollTask(res.task_id, "", null);
        if (finished) break;
        await new Promise((r) => setTimeout(r, 800));
      }
      finishProgress(row, true);
    } catch (err) {
      addErrorRow(collection, err.message);
      finishProgress(row, false);
    }
  } else {
    finishProgress(row, false);
  }
  btn.disabled = false;
  loadCollections();
}

async function doSearch() {
  const collection = $("qColl").value;
  const q = $("qText").value.trim();
  if (!q) return;
  $("results").innerHTML = '<div class="muted">检索中…</div>';
  try {
    const url = "/api/search?collection=" + encodeURIComponent(collection)
      + "&q=" + encodeURIComponent(q)
      + "&mode=" + encodeURIComponent($("qMode").value)
      + "&limit=5";
    const data = await api(url);
    $("results").innerHTML = data.results.length
      ? data.results.map((r) => `<div class="res">
          <div class="meta">${esc(r.relative_path)} · ${esc(r.content_type)} · score ${Number(r.score).toFixed(3)} · ${esc(r.matched_by)}${r.rerank_score != null ? " · rerank " + Number(r.rerank_score).toFixed(3) : ""}${r.modified_at ? " · 修改于 " + esc(r.modified_at.slice(0, 16).replace("T", " ")) : ""}</div>
          <pre>${esc(r.text).slice(0, 600)}</pre></div>`).join("")
      : '<div class="muted">无结果</div>';
  } catch (err) {
    $("results").innerHTML = `<div class="error">${esc(err.message)}</div>`;
  }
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
$("qText").addEventListener("keydown", (e) => { if (e.key === "Enter") doSearch(); });

loadHealth();
loadCollections();
setInterval(loadCollections, 5000);
setInterval(loadHealth, 15000);
</script>
</body>
</html>
"""
