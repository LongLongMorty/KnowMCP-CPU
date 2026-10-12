from __future__ import annotations

from knowmcp.config import WatchSettings, WatchTarget
from knowmcp.watcher import FileWatcher


def _watcher(app, corpus) -> FileWatcher:
    settings = WatchSettings(
        enabled=True,
        debounce_seconds=0.05,
        targets=[WatchTarget(path=str(corpus), collection="watched")],
    )
    return FileWatcher(settings, app.pipeline)


def test_watcher_indexes_and_removes(app, corpus):
    watcher = _watcher(app, corpus)
    target_file = corpus / "knowmcp.md"

    watcher.process_paths([str(target_file)])
    results = app.retrieval.search("watched", "local knowledge base", limit=5)
    assert results
    assert results[0].relative_path == "knowmcp.md"

    target_file.unlink()
    watcher.process_paths([str(target_file)])
    assert app.pipeline.collection_stats("watched")["vectors"] == 0


def test_watcher_ignores_paths_outside_targets(app, corpus, tmp_path):
    watcher = _watcher(app, corpus)
    outside = tmp_path / "outside.md"
    outside.write_text("# outside\n\nnot watched", encoding="utf-8")

    watcher.submit(str(outside))
    watcher.flush()
    assert "watched" not in app.store.list_collections()


def test_watcher_defers_to_task_manager(app, corpus):
    settings = WatchSettings(
        enabled=True,
        debounce_seconds=0.05,
        targets=[WatchTarget(path=str(corpus), collection="watched")],
    )

    class _SpyTasks:
        def __init__(self) -> None:
            self.jobs = []

        def submit(self, fn):
            self.jobs.append(fn)
            return "t1"

        def report(self, processed, total, phase=""):
            return None

    spy = _SpyTasks()
    watcher = FileWatcher(settings, app.pipeline, tasks=spy)

    watcher.process_paths([str(corpus / "knowmcp.md")])
    assert len(spy.jobs) == 1
    assert "watched" not in app.store.list_collections()  # deferred, not run yet

    spy.jobs[0]()
    assert "watched" in app.store.list_collections()
