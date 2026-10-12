from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path

from ..logging import get_logger
from ..models import ContentType
from .base import Parser, TextBlock
from .document import DocumentParser

logger = get_logger(__name__)

# Old binary Office formats python libraries cannot read directly.
LEGACY_EXTENSIONS = frozenset({".doc", ".ppt"})

_COMMON_SOFFICE = (
    r"C:\Program Files\LibreOffice\program\soffice.exe",
    r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
    "/Applications/LibreOffice.app/Contents/MacOS/soffice",
    "/usr/bin/soffice",
    "/usr/lib/libreoffice/program/soffice",
)


def find_soffice(configured: str = "") -> str | None:
    if configured:
        return configured if Path(configured).exists() else None
    found = shutil.which("soffice") or shutil.which("soffice.exe")
    if found:
        return found
    for candidate in _COMMON_SOFFICE:
        if Path(candidate).exists():
            return candidate
    return None


class LegacyOfficeParser(Parser):
    """Parses legacy .doc/.ppt by converting to .docx/.pptx via LibreOffice.

    Requires LibreOffice (`soffice`). When it is missing, parsing raises a clear
    error that the pipeline records (the file is skipped, the run continues).
    """

    content_type = ContentType.DOCUMENT
    extensions = LEGACY_EXTENSIONS

    def __init__(
        self,
        soffice: str | None = None,
        delegate: DocumentParser | None = None,
        timeout: float = 120.0,
        enabled: bool = True,
    ) -> None:
        if soffice and Path(soffice).exists():
            self._soffice = soffice
        else:
            self._soffice = find_soffice()
        self._delegate = delegate or DocumentParser()
        self._timeout = timeout
        self._enabled = enabled

    def parse(self, path: Path) -> list[TextBlock]:
        if not self._enabled:
            raise RuntimeError("legacy .doc/.ppt parsing is disabled")
        if not self._soffice:
            raise RuntimeError(
                f"Reading '{path.suffix}' requires LibreOffice. Install it, or set "
                "KNOWMCP_OFFICE__SOFFICE_PATH to soffice(.exe)."
            )
        target = "docx" if path.suffix.lower() == ".doc" else "pptx"
        with tempfile.TemporaryDirectory(prefix="knowmcp-office-") as tmp:
            profile = Path(tmp) / "profile"
            cmd = [
                self._soffice,
                f"-env:UserInstallation={profile.as_uri()}",
                "--headless",
                "--convert-to",
                target,
                "--outdir",
                tmp,
                str(path),
            ]
            try:
                proc = subprocess.run(
                    cmd, capture_output=True, timeout=self._timeout, check=False
                )
            except subprocess.TimeoutExpired as exc:
                raise RuntimeError(f"LibreOffice conversion timed out: {path}") from exc
            converted = Path(tmp) / f"{path.stem}.{target}"
            if not converted.exists():
                detail = (proc.stderr or b"").decode("utf-8", "replace")[:300]
                raise RuntimeError(
                    f"LibreOffice conversion failed for {path.name}: {detail or proc.returncode}"
                )
            return self._delegate.parse(converted)
