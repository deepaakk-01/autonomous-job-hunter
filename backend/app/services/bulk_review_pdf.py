"""A paginated, local PDF of the reviewed application draft."""
from hashlib import sha256
from io import BytesIO
import json
from xml.sax.saxutils import escape

from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer


def preview_hash(draft):
    return sha256(json.dumps(draft, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def review_pdf(draft, answers):
    buffer = BytesIO()
    heading = ParagraphStyle("ReviewHeading", fontName="Helvetica-Bold", fontSize=19, leading=24,
                             textColor=HexColor("#17324d"), spaceAfter=10)
    sub = ParagraphStyle("ReviewSub", fontName="Helvetica-Bold", fontSize=11, leading=15, spaceAfter=6)
    body = ParagraphStyle("ReviewBody", fontName="Helvetica", fontSize=10, leading=14,
                          spaceAfter=5, splitLongWords=True)
    muted = ParagraphStyle("ReviewMuted", parent=body, textColor=HexColor("#536577"), spaceAfter=15)
    job = draft["title"] + " - " + draft["employer"]

    def plain(text, style):
        return Paragraph("<br/>".join(escape(line) for line in str(text).splitlines()), style)

    def page(section):
        return [plain("DRAFT ONLY - NOT SENT", sub), plain(section, heading), plain(job, muted)]

    story = page("Tailored resume")
    story.extend(plain(line, body) for line in draft["resume_text"].splitlines() if line.strip())
    story += [PageBreak(), *page("Cover letter")]
    story.extend(plain(paragraph, body) for paragraph in draft["cover_letter_text"].split("\n\n") if paragraph.strip())
    story += [PageBreak(), *page("Answer worksheet")]
    if draft["needs_manual_check"]:
        story.append(plain("Application availability needs a manual check.", muted))
    story.append(plain("These notes are not a submission. Check the employer's actual questions.", muted))
    for field, answer in zip(draft["answers"], answers, strict=True):
        story.extend((plain(field["label"], sub), plain(answer.strip() or "[Needs your answer]", body), Spacer(1, 5)))

    def footer(canvas, doc):
        canvas.saveState()
        canvas.setFillColor(HexColor("#536577"))
        canvas.setFont("Helvetica", 9)
        canvas.drawString(45, 28, "Job Hunter | Application review")
        canvas.drawRightString(A4[0]-45, 28, str(doc.page))
        canvas.restoreState()

    SimpleDocTemplate(buffer, pagesize=A4, title="Application draft review", author="Job Hunter",
                      leftMargin=45, rightMargin=45, topMargin=39, bottomMargin=47).build(
                          story, onFirstPage=footer, onLaterPages=footer)
    return buffer.getvalue()
