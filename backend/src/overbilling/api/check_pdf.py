"""Run on every upload before it is accepted: python -m overbilling.api.check_pdf PATH

Exits 0 if the invoice can be read and every page drawn within the limits. A reason worth
showing the uploader is printed; anything else counts as too complex or damaged.
"""

import os
import resource
import sys
import threading
import time
from pathlib import Path

import pypdfium2

from overbilling.api.documents import MAX_PAGES, page_png
from overbilling.invoice_pdf import read_invoice
from overbilling.pdfium import LOCK

MB = 1024 * 1024
# two of these and the API itself fit in the container
MAX_RESIDENT = 280 * MB
LINUX = sys.platform == "linux"


def _resident() -> int:
    if LINUX:
        status = Path("/proc/self/status").read_text()
        return int(status.split("VmRSS:")[1].split()[0]) * 1024
    # macOS reports the peak, in bytes
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss


def _watch() -> None:
    while _resident() <= MAX_RESIDENT:
        time.sleep(0.02)
    os._exit(3)


def _limit_memory() -> None:
    if LINUX:
        # a backstop for an allocation too sudden for the watcher
        resource.setrlimit(resource.RLIMIT_DATA, (2 * MAX_RESIDENT, 2 * MAX_RESIDENT))
        # if the container runs out all the same, this process is the one to kill
        Path("/proc/self/oom_score_adj").write_text("1000")
    threading.Thread(target=_watch, daemon=True).start()


def _page_count(pdf: Path) -> int:
    with LOCK:
        document = pypdfium2.PdfDocument(pdf)
        try:
            return len(document)
        finally:
            document.close()


def main() -> None:
    pdf = Path(sys.argv[1])
    _limit_memory()
    try:
        pages = _page_count(pdf)
    except pypdfium2.PdfiumError:
        print("The PDF is damaged or password protected.")
        raise SystemExit(1) from None
    if not 1 <= pages <= MAX_PAGES:
        print(f"The PDF must have between 1 and {MAX_PAGES} pages.")
        raise SystemExit(1)
    read_invoice(pdf)
    for number in range(1, pages + 1):
        page_png(pdf, number)


if __name__ == "__main__":
    main()
