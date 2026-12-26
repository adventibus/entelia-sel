"""``acme/pdf``: an independent developer's Worker Package, built with the Entelia SDK and the SEL
library alone (nothing in Entelia or SEL knows it). One Tool, ``acme.pdf``: ``text`` answers the
text of a PDF document, page by page, read with PDFium (``pypdfium2``, a native library).

``invoke`` answers every request it can decide, bad input included (``refused``). An exception is
"no answer now": the Worker retries the same request, and the executor's other callers wait
behind it. Raise only for what passes (a backend not reachable), never for the input.

PDFium is not thread-safe, and a Worker runs several activations at once: every use of it is
serialized (``PDFIUM``); two documents read at the same time corrupt its heap otherwise."""

from __future__ import annotations

import base64
import binascii
import threading

import pypdfium2 as pdfium
from entelia_std import protocol as P
from entelia_std.keyed import Job
from entelia_std.tool import ToolService, ToolState

MAX_BYTES = 20 * 1024 * 1024
PDFIUM = threading.Lock()  # one PDFium call at a time in this process


class PdfState(ToolState):
    format: int = 4


class Pdf(ToolService[PdfState]):
    type = "acme.pdf"
    effect = "read"
    OPS = frozenset({"text"})

    def invoke(self, s: PdfState, job: Job) -> dict:
        data = job.req.get("data")
        if not isinstance(data, str) or len(data) > MAX_BYTES * 4 // 3 + 4:
            return P.refused("bad_request")
        try:
            raw = base64.b64decode(data, validate=True)
        except (binascii.Error, ValueError):
            return P.refused("not_a_pdf")
        with PDFIUM:
            try:
                doc = pdfium.PdfDocument(raw)
            except (ValueError, pdfium.PdfiumError):
                return P.refused("not_a_pdf")
            try:  # a document that opens can still have pages that do not load: answered, never raised
                pages = [doc[i].get_textpage().get_text_range() for i in range(len(doc))]
            except pdfium.PdfiumError:
                return P.refused("not_a_pdf")
            finally:
                doc.close()
        return P.ok({"pages": len(pages), "text": [p.replace("\r\n", "\n").strip() for p in pages]})
