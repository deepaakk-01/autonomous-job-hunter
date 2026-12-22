"""Shared single-page layout for preview, PDF and editable Word downloads."""

from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
import re
from xml.sax.saxutils import escape, quoteattr

from docx import Document
from docx.opc.constants import RELATIONSHIP_TYPE
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt, RGBColor
from pypdf import PdfReader
from reportlab import __file__ as reportlab_file
from reportlab.lib.colors import HexColor
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import Paragraph

ACCENT = "21252B"
INK = "202124"


class ApplicationDocumentError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Span:
    text: str
    url: str = ""
    bold: bool = False


@dataclass(frozen=True)
class Row:
    kind: str
    spans: tuple[Span, ...]

    @property
    def text(self) -> str:
        value = "".join(span.text for span in self.spans)
        return "• " + value if self.kind == "bullet" else value


def row(kind: str, text: str) -> Row:
    return Row(kind, (Span(text),))


# Point size, leading, space before, bold.
STYLE = {
    "name": (25, 31, 0, True), "location": (10.5, 14, 0, False), "contact": (10.5, 14, 2, False),
    "section": (11.5, 17, 9, True), "entry": (10.75, 14, 4, True), "text": (10.5, 14, 1, False),
    "bullet": (10.5, 14, 1, False), "letter": (11, 16, 11, False),
}
_MARGIN = 45
_WIDTH = A4[0] - 2 * _MARGIN
_HEIGHT = A4[1] - 2 * _MARGIN - 16
_CENTERED = {"name", "location", "contact"}


def _fonts(rows: list[Row]) -> tuple[str, str, str]:
    characters = {ord(c) for line in rows for c in line.text if not c.isspace()}
    files = Path(reportlab_file).parent / "fonts"
    for index, (regular, bold, office_name) in enumerate((
        (Path("C:/Windows/Fonts/arial.ttf"), Path("C:/Windows/Fonts/arialbd.ttf"), "Arial"),
        (Path("/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf"),
         Path("/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf"), "Liberation Sans"),
        (files / "Vera.ttf", files / "VeraBd.ttf", "Bitstream Vera Sans"),
    )):
        if not regular.is_file() or not bold.is_file():
            continue
        names = (f"ApplicationBody{index}", f"ApplicationBold{index}")
        fonts = (TTFont(names[0], regular), TTFont(names[1], bold))
        if all(characters <= font.face.charToGlyph.keys() for font in fonts):
            for font in fonts:
                pdfmetrics.registerFont(font)
            return *names, office_name
    raise ApplicationDocumentError("font_coverage", "A font that can reproduce the source text is unavailable.")


def _paragraph(line: Row, regular: str, bold: str) -> Paragraph:
    size, leading, _, heavy = STYLE[line.kind]
    safe = "".join(
        f'<link href={quoteattr(span.url)} color="#{ACCENT}"><u>{escape(span.text)}</u></link>'
        if span.url else f'<font name="{bold}">{escape(span.text)}</font>' if span.bold else escape(span.text)
        for span in line.spans
    )
    return Paragraph(safe, ParagraphStyle(
        "Application", fontName=bold if heavy else regular, fontSize=size, leading=leading,
        textColor=HexColor("#" + INK),
        **({"alignment": TA_CENTER} if line.kind in _CENTERED else {}),
        leftIndent=13 if line.kind == "bullet" else 0,
        bulletFontName=regular, bulletFontSize=size,
        splitLongWords=False,
    ), bulletText="•" if line.kind == "bullet" else None)


def render_pair(rows: list[Row]) -> tuple[bytes, bytes]:
    """Fail closed if the content won't fit a readable page."""
    if any(re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ufffe\uffff]", line.text) for line in rows):
        raise ApplicationDocumentError("unsupported_characters", "The document includes unsupported control characters.")
    regular, bold, office_name = _fonts(rows)
    measured = []
    total = 0
    # Measure with a horizontal reserve for differences between Word and PDF line breaking.
    width = _WIDTH - 18
    for line in rows:
        size, _, space, heavy = STYLE[line.kind]
        font = bold if heavy else regular
        if any(pdfmetrics.stringWidth(word, font, size) > width - 13 for word in line.text.split()):
            raise ApplicationDocumentError("one_page_limit", "An unbreakable item exceeds the page width.")
        paragraph = _paragraph(line, regular, bold)
        _, height = paragraph.wrap(width, _HEIGHT)
        total += space + height
        measured.append((line, paragraph, height))
    if total > _HEIGHT:
        raise ApplicationDocumentError("one_page_limit", "The application document exceeds the one-page limit.")
    # Use a little more separation when substantive content leaves room.
    # Sparse inputs retain their natural height.
    gaps = sum(line.kind in {"section", "entry"} for line in rows)
    extra_gap = min(2.0, max(0.0, (_HEIGHT * 0.91 - total) / gaps)) if gaps and total > _HEIGHT * 0.65 else 0
    pdf, word = BytesIO(), BytesIO()
    canvas = Canvas(pdf, pagesize=A4, invariant=True, title="Application document")
    doc = Document()
    page = doc.sections[0]
    page.page_width, page.page_height = map(Pt, A4)
    page.top_margin = page.bottom_margin = page.left_margin = page.right_margin = Pt(_MARGIN)
    y = A4[1] - _MARGIN
    for line, paragraph, height in measured:
        size, leading, space, heavy = STYLE[line.kind]
        if line.kind in {"section", "entry"}:
            space += extra_gap
        y -= space + height
        paragraph.drawOn(canvas, _MARGIN + (9 if line.kind in _CENTERED else 0), y)
        p = doc.add_paragraph(style={"section": "Heading 1", "bullet": "List Bullet"}.get(line.kind, "Normal"))
        fmt = p.paragraph_format
        fmt.space_before, fmt.space_after, fmt.line_spacing = Pt(space), Pt(0), Pt(leading)
        fmt.keep_with_next = line.kind in {"name", "location", "section", "entry"}
        fmt.keep_together = True
        fmt.widow_control = False
        if line.kind == "bullet":
            fmt.left_indent, fmt.first_line_indent = Pt(13), Pt(-13)
        if line.kind in _CENTERED:
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        if line.kind == "section":
            canvas.setStrokeColor(HexColor("#575B60"))
            canvas.setLineWidth(0.45)
            canvas.line(_MARGIN, y + 1, A4[0] - _MARGIN, y + 1)
            border = OxmlElement("w:pBdr")
            bottom = OxmlElement("w:bottom")
            for key, value in {"val": "single", "sz": "4", "space": "1", "color": "575B60"}.items():
                bottom.set(qn(f"w:{key}"), value)
            border.append(bottom)
            p._p.get_or_add_pPr().insert_element_before(border, "w:spacing", "w:ind", "w:jc")
        for span in line.spans:
            run = p.add_run(span.text)
            run.font.name, run.font.size, run.font.bold = office_name, Pt(size), heavy or span.bold
            run.font.color.rgb = RGBColor.from_string(ACCENT if span.url else INK)
            if span.url:
                run.font.underline = True
                link = OxmlElement("w:hyperlink")
                link.set(qn("r:id"), p.part.relate_to(span.url, RELATIONSHIP_TYPE.HYPERLINK, is_external=True))
                link.append(run._element)
                p._p.append(link)
    canvas.showPage()
    canvas.save()
    if len(PdfReader(pdf).pages) != 1:
        raise ApplicationDocumentError("one_page_limit", "The rendered PDF did not fit on one page.")
    doc.save(word)
    return pdf.getvalue(), word.getvalue()
