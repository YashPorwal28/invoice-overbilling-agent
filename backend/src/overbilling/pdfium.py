"""PDFium is not thread safe, so every call into it is made holding this lock."""

import threading

LOCK = threading.Lock()
