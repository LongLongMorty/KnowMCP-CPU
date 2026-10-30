import pytest

from knowmcp.config import EmbeddingSettings, IndexingSettings, OcrSettings, Settings
from knowmcp.hardware import detect_hardware, resolve_resources

GB = 1024**3


def _hw(physical, ram_gb, logical=None):
    return {
        "physical_cores": physical,
        "logical_cores": logical or physical * 2,
        "total_ram_bytes": ram_gb * GB,
    }


@pytest.mark.parametrize(
    ("physical", "ram_gb", "workers", "ocr", "embed"),
    [
        (4, 16, 2, 2, 4),  # i5-1135G7 / 1155G7 laptop
        (6, 16, 3, 2, 6),  # i5-11400H
        (24, 32, 4, 6, 24),  # dev box keeps the old 4 workers
        (4, 8, 1, 4, 4),  # low RAM: a single parse worker
        (1, 4, 1, 1, 1),
    ],
)
def test_auto_values_follow_cores_and_ram(physical, ram_gb, workers, ocr, embed):
    settings = Settings()
    resources = resolve_resources(settings, _hw(physical, ram_gb))
    assert settings.indexing.max_workers == workers
    assert settings.ocr.num_threads == ocr
    assert settings.embedding.num_threads == embed
    assert settings.embedding.n_threads == embed
    assert resources["max_workers"] == workers
    assert set(resources["auto"]) == {
        "indexing.max_workers", "ocr.num_threads",
        "embedding.num_threads", "embedding.n_threads",
    }


def test_explicit_values_are_kept():
    settings = Settings(
        indexing=IndexingSettings(max_workers=3),
        ocr=OcrSettings(num_threads=1),
        embedding=EmbeddingSettings(num_threads=2, n_threads=5),
    )
    resources = resolve_resources(settings, _hw(24, 32))
    assert settings.indexing.max_workers == 3
    assert settings.ocr.num_threads == 1
    assert settings.embedding.num_threads == 2
    assert settings.embedding.n_threads == 5
    assert resources["auto"] == []


def test_ocr_threads_follow_explicit_workers():
    settings = Settings(indexing=IndexingSettings(max_workers=1))
    resolve_resources(settings, _hw(4, 16))
    assert settings.ocr.num_threads == 4


def test_resolve_is_idempotent():
    settings = Settings()
    resolve_resources(settings, _hw(4, 16))
    again = resolve_resources(settings, _hw(24, 32))
    assert settings.indexing.max_workers == 2
    assert again["auto"] == []


def test_unknown_ram_does_not_force_single_worker():
    settings = Settings()
    resolve_resources(settings, {"physical_cores": 6, "logical_cores": 12, "total_ram_bytes": None})
    assert settings.indexing.max_workers == 3


def test_detect_hardware_falls_back_without_physical_count(monkeypatch):
    psutil = pytest.importorskip("psutil")
    monkeypatch.setattr(psutil, "cpu_count", lambda logical=True: 8 if logical else None)
    hw = detect_hardware()
    assert hw["physical_cores"] == 4
    assert hw["logical_cores"] == 8
    assert hw["total_ram_bytes"] > 0
