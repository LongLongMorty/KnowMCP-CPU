import sys
import types

import pytest

from knowmcp.ocr.rapidocr import RapidOcrEngine


@pytest.fixture
def fake_rapidocr(monkeypatch):
    calls = []

    class FakeRapidOCR:
        def __init__(self, **kwargs):
            calls.append(kwargs)

        def __call__(self, image):
            return [[None, "hello"]], None

    module = types.ModuleType("rapidocr_onnxruntime")
    module.RapidOCR = FakeRapidOCR
    monkeypatch.setitem(sys.modules, "rapidocr_onnxruntime", module)
    return calls


def test_num_threads_is_passed_to_onnxruntime(fake_rapidocr):
    engine = RapidOcrEngine(num_threads=2)
    assert engine.image_to_text(b"img") == "hello"
    assert fake_rapidocr == [
        {"use_angle_cls": False, "intra_op_num_threads": 2, "inter_op_num_threads": 1}
    ]


def test_zero_threads_keeps_rapidocr_defaults(fake_rapidocr):
    RapidOcrEngine(num_threads=0, angle_cls=True).image_to_text(b"img")
    assert fake_rapidocr == [{"use_angle_cls": True}]
