"""Render an invoice as a PDF in one of the supplier layouts."""

from pathlib import Path

from reportlab.lib.pagesizes import A4
from reportlab.pdfgen.canvas import Canvas

from overbilling.datagen import layouts_dev, layouts_heldout
from overbilling.models import Invoice

LAYOUTS = layouts_dev.LAYOUTS | layouts_heldout.LAYOUTS


def render_invoice(invoice: Invoice, layout: str, path: Path) -> None:
    canvas = Canvas(str(path), pagesize=A4, invariant=1)
    canvas.setTitle(f"Invoice {invoice.invoice_number}")
    canvas.setAuthor(invoice.supplier_name)
    LAYOUTS[layout](canvas, invoice)
    canvas.save()
