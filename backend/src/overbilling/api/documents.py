"""Invoice PDFs: checking uploads and drawing pages."""

import io
import os
import subprocess
import sys
import threading
from pathlib import Path

import pypdfium2

from overbilling.pdfium import LOCK

MAX_PAGES = 10
SCALE = 2.0  # 144 dpi
# a page larger than this many points per side would make a very large image
MAX_SIDE = 2000.0
CHECK_SECONDS = 20
CHECKS_AT_ONCE = threading.BoundedSemaphore(2)
TOO_COMPLEX = "The PDF is too complex or damaged."


class BadUpload(Exception):
    pass


class Busy(Exception):
    pass


def check_upload(pdf: Path) -> None:
    """Reads and draws the file in a process of its own, with a time and a memory limit.

    A file that passes costs no more when the check and the pages read it again.
    """
    if not CHECKS_AT_ONCE.acquire(timeout=30):
        raise Busy("Other uploads are being checked. Try again in a moment.")
    try:
        done = subprocess.run(
            [sys.executable, "-m", "overbilling.api.check_pdf", str(pdf)],
            capture_output=True,
            text=True,
            timeout=CHECK_SECONDS,
            # no token, key or database address: it has no use for them
            env={"PATH": os.environ.get("PATH", "")},
        )
    except subprocess.TimeoutExpired:
        raise BadUpload(TOO_COMPLEX) from None
    finally:
        CHECKS_AT_ONCE.release()
    if done.returncode != 0:
        raise BadUpload(done.stdout.strip() or TOO_COMPLEX)


def page_count(pdf: Path) -> int:
    """0 if the file cannot be opened."""
    with LOCK:
        try:
            document = pypdfium2.PdfDocument(pdf)
        except (pypdfium2.PdfiumError, FileNotFoundError):
            return 0
        try:
            return len(document)
        finally:
            document.close()


def page_png(pdf: Path, number: int) -> bytes | None:
    """None if the document has no such page."""
    # everything from pdfium is closed here, or the garbage collector would do it unlocked
    with LOCK:
        document = pypdfium2.PdfDocument(pdf)
        try:
            if not 1 <= number <= len(document):
                return None
            page = document[number - 1]
            scale = min(SCALE, SCALE * MAX_SIDE / max(page.get_size()))
            bitmap = page.render(scale=scale)
            image = bitmap.to_pil().copy()
            bitmap.close()
        finally:
            document.close()
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()
