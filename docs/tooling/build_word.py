"""Build an editable Word knowledge base from Markdown and local rendered diagrams."""
from __future__ import annotations

import hashlib
import json
import math
import re
import sys
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[2]
BUILD = ROOT / "docs/.build"
sys.path.insert(0, str(BUILD / "python"))
from docx import Document
from docx.enum.section import WD_SECTION_START
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor
from markdown_it import MarkdownIt
from PIL import Image

BLUE = "155B9B"
INK = "20364D"
GRAY = "597083"
PARSER = MarkdownIt("commonmark").enable("table")


def elem(tag, **attributes):
    item = OxmlElement(tag)
    for name, value in attributes.items():
        item.set(qn("w:" + name), str(value))
    return item


def slug(text):
    return re.sub(r"[^\w\- ]", "", text.lower()).replace(" ", "-")


def bookmark(text):
    return "kb_" + hashlib.sha1(text.encode()).hexdigest()[:24]


def field(paragraph, code, fallback=""):
    r = paragraph.add_run()
    r._r.append(elem("w:fldChar", fldCharType="begin"))
    instruction = OxmlElement("w:instrText")
    instruction.set(qn("xml:space"), "preserve")
    instruction.text = code
    r._r.append(instruction)
    r._r.append(elem("w:fldChar", fldCharType="separate"))
    paragraph.add_run(fallback)
    paragraph.add_run()._r.append(elem("w:fldChar", fldCharType="end"))


class Builder:
    def __init__(self):
        self.doc = Document()
        self.manifest = json.loads((BUILD / "diagram-manifest.json").read_text())
        self.by_id = {x["id"]: x for x in self.manifest}
        self.counter = 0
        self.figure_counter = 0
        self.table_counter = 0
        self.original_tables = 0
        self.bookmarks = 0
        self.layouts = []
        self.configure()

    def configure(self):
        d = self.doc
        props = d.core_properties
        props.title = "RepoPilot — Developer Knowledge Base"
        props.subject = "Architecture, workflows, agents, APIs, memory, and operations"
        props.author = "RepoPilot project documentation"
        props.keywords = "RepoPilot, architecture, onboarding, LangGraph, FastAPI, React"
        styles = d.styles
        for name in ("Normal", "Body Text", "List Paragraph"):
            styles[name].font.name = "Calibri"
            styles[name].font.size = Pt(11)
            styles[name].font.color.rgb = RGBColor.from_string(INK)
            styles[name].paragraph_format.space_after = Pt(7)
            styles[name].paragraph_format.line_spacing = 1.08
        for name, size in [("Title", 34), ("Subtitle", 17), ("Heading 1", 22), ("Heading 2", 15), ("Heading 3", 12)]:
            styles[name].font.name = "Calibri"
            styles[name].font.size = Pt(size)
            styles[name].font.color.rgb = RGBColor.from_string(BLUE)
            styles[name].paragraph_format.keep_with_next = True
            styles[name].paragraph_format.space_before = Pt(15)
            styles[name].paragraph_format.space_after = Pt(8)
        styles["Heading 1"].paragraph_format.page_break_before = True
        styles["Caption"].font.name = "Calibri"
        styles["Caption"].font.size = Pt(10)
        styles["Caption"].font.color.rgb = RGBColor.from_string(GRAY)
        styles["Caption"].paragraph_format.keep_with_next = True
        if "Code Block" not in styles:
            styles.add_style("Code Block", 1)
        code = styles["Code Block"]
        code.font.name = "Consolas"
        code.font.size = Pt(9)
        code.paragraph_format.space_before = Pt(4)
        code.paragraph_format.space_after = Pt(6)
        code.paragraph_format.keep_together = True
        self.page(d.sections[0], "A4", False)
        header = d.sections[0].header.paragraphs[0]
        header.text = "REPOPILOT  /  DEVELOPER KNOWLEDGE BASE"
        header.runs[0].font.size = Pt(8)
        header.runs[0].font.color.rgb = RGBColor.from_string(GRAY)
        footer = d.sections[0].footer.paragraphs[0]
        footer.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        footer.add_run("RepoPilot  •  ").font.size = Pt(8)
        field(footer, "PAGE", "1")
        footer.add_run(" / ").font.size = Pt(8)
        field(footer, "NUMPAGES", "1")
        d.settings.element.append(elem("w:updateFields", val="true"))

    @staticmethod
    def page(section, paper="A4", landscape=False):
        w, h = (8.27, 11.69) if paper == "A4" else (11.69, 16.54)
        if landscape:
            w, h = h, w
        section.page_width, section.page_height = Inches(w), Inches(h)
        section.top_margin = section.bottom_margin = Inches(.65)
        section.left_margin = section.right_margin = Inches(.65)
        section.header_distance = section.footer_distance = Inches(.28)
        section.orientation = 1 if landscape else 0
        return w - 1.3, h - 2.25

    def link(self, p, text, target, bold=False, italic=False):
        hyperlink = OxmlElement("w:hyperlink")
        if target.startswith("#"):
            hyperlink.set(qn("w:anchor"), bookmark(target[1:]))
        else:
            if not re.match(r"^[a-z]+://", target):
                target = "../" + target
            relation = p.part.relate_to(target, "http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink", is_external=True)
            hyperlink.set(qn("r:id"), relation)
        run = OxmlElement("w:r")
        props = OxmlElement("w:rPr")
        props.append(elem("w:color", val=BLUE))
        props.append(elem("w:u", val="single"))
        if bold:
            props.append(elem("w:b"))
        if italic:
            props.append(elem("w:i"))
        run.append(props)
        content = OxmlElement("w:t")
        content.text = text
        content.set(qn("xml:space"), "preserve")
        run.append(content)
        hyperlink.append(run)
        p._p.append(hyperlink)

    def inline(self, p, token):
        bold = italic = False
        target = None
        for child in token.children or []:
            kind = child.type
            if kind == "strong_open": bold = True
            elif kind == "strong_close": bold = False
            elif kind == "em_open": italic = True
            elif kind == "em_close": italic = False
            elif kind == "link_open": target = child.attrGet("href")
            elif kind == "link_close": target = None
            elif kind in ("softbreak", "hardbreak"):
                p.add_run(" " if kind == "softbreak" else "\n")
            elif kind in ("text", "code_inline", "html_inline"):
                value = child.content.replace("<br/>", "\n").replace("<br>", "\n")
                # Camel-case/path identifiers can otherwise force Word tables wider.
                if kind == "code_inline":
                    value = re.sub(r"([/_])", r"\1\u200b", value) if False else value
                if target:
                    self.link(p, value, target, bold, italic)
                else:
                    r = p.add_run(value)
                    r.bold, r.italic = bold, italic
                    if kind == "code_inline":
                        r.font.name = "Consolas"
                        r.font.size = Pt(9)

    def heading(self, text, level):
        p = self.doc.add_paragraph(style=f"Heading {min(level, 3)}")
        self.inline(p, PARSER.parseInline(text)[0])
        self.bookmarks += 1
        p._p.insert(0, elem("w:bookmarkStart", id=self.bookmarks, name=bookmark(slug(text))))
        p._p.append(elem("w:bookmarkEnd", id=self.bookmarks))
        return p

    def cover(self):
        p = self.doc.add_paragraph("ENGINEERING REFERENCE", "Subtitle")
        p.paragraph_format.space_before = Inches(1.25)
        self.doc.add_paragraph("RepoPilot", "Title")
        self.doc.add_paragraph("Developer Knowledge Base", "Subtitle")
        self.doc.add_paragraph("Understand the product. Trace a request. Find the code.")
        p = self.doc.add_paragraph("Architecture • Agents • APIs • Chat memory • Operations")
        p.paragraph_format.space_before = Pt(20)
        self.doc.add_paragraph("Implementation snapshot: 30 October 2026")
        self.doc.add_paragraph("Based on ARCHITECTURE.md, with all source tables and 11 architecture diagrams retained. Four additional workflow panels explain the longest sequence.")
        self.doc.add_paragraph("Reading note", "Heading 2")
        self.doc.add_paragraph("Start with the onboarding guide, then use the clickable contents or Word's Navigation Pane. Detailed diagrams use larger pages where needed; continued figures preserve overlap so no arrows or labels are lost.")
        self.doc.add_paragraph("Source paths are repository-relative. Keep this document in docs/ for local file links to resolve. The source code—not a diagram or successful API call—remains authoritative.")
        self.doc.add_paragraph("Local-development architecture; not a claim of production readiness.")

    def contents(self):
        self.heading("Contents", 1)
        field(self.doc.add_paragraph(), 'TOC \\o "1-2" \\h \\z \\u', "Open in Word and update this field to populate page numbers.")
        self.doc.add_paragraph("Blue entries are clickable. Large diagram pages are intentional; return to the next numbered section for the detailed explanation.")

    def table(self, tokens, start, original):
        rows = []
        row = []
        header = True
        i = start + 1
        while tokens[i].type != "table_close":
            t = tokens[i]
            if t.type == "tr_open": row = []
            elif t.type == "inline": row.append(t)
            elif t.type == "tr_close": rows.append(row)
            i += 1
        table = self.doc.add_table(rows=0, cols=len(rows[0]))
        table.style = "Table Grid"
        table.autofit = False
        width = 6.97
        cols = len(rows[0])
        # First columns carry labels; remaining prose needs room.
        weights = {2: [.31, .69], 3: [.24, .38, .38], 4: [.26, .24, .34, .16]}.get(cols, [1/cols]*cols)
        for col, share in zip(table.columns, weights): col.width = Inches(width * share)
        for ri, items in enumerate(rows):
            r = table.add_row()
            r._tr.get_or_add_trPr().append(elem("w:cantSplit"))
            if ri == 0: r._tr.get_or_add_trPr().append(elem("w:tblHeader"))
            for ci, token in enumerate(items):
                cell = r.cells[ci]
                cell.width = Inches(width * weights[ci])
                shade = "155B9B" if ri == 0 else ("EEF5FC" if ri % 2 else "FFFFFF")
                cell._tc.get_or_add_tcPr().append(elem("w:shd", fill=shade))
                margins = OxmlElement("w:tcMar")
                for edge in ("top", "left", "bottom", "right"):
                    margins.append(elem(f"w:{edge}", w="85", type="dxa"))
                cell._tc.get_or_add_tcPr().append(margins)
                p = cell.paragraphs[0]
                p.paragraph_format.space_after = Pt(3)
                p.paragraph_format.line_spacing = 1.02
                self.inline(p, token)
                for run in p.runs:
                    run.font.size = Pt(9.5)
                    if ri == 0:
                        run.bold = True
                        run.font.color.rgb = RGBColor(255, 255, 255)
                # All header XML text, including any links, must contrast.
                if ri == 0:
                    for run in p._p.xpath(".//w:r"):
                        props = run.find(qn("w:rPr"))
                        if props is None:
                            props = OxmlElement("w:rPr"); run.insert(0, props)
                        props.append(elem("w:color", val="FFFFFF"))
        self.doc.add_paragraph().paragraph_format.space_after = Pt(3)
        self.table_counter += 1
        self.original_tables += bool(original)
        return i + 1

    def figure(self, item):
        self.figure_counter += 1
        w, h, font = item["width"], item["height"], item["min_font"]
        candidates = [("A4", False, 6.97, 9.44), ("A4", True, 10.39, 6.02),
                      ("A3", False, 10.39, 14.29), ("A3", True, 15.24, 9.44)]
        choice = next((c for c in candidates if min(c[2]/w, c[3]/h) * font * 72 >= 8), None)
        crops = []
        if choice is None:
            # Preserve every pixel across continued panels at readable scale.
            # Large wide diagrams use overlapping horizontal/vertical tiles.
            choice = ("A3", True, 15.24, 9.44)
            scale = 8.6 / (font * 72)
            crop_w = min(w, choice[2] / scale)
            crop_h = min(h, choice[3] / scale)
            nx, ny = math.ceil(w/crop_w), math.ceil(h/crop_h)
            image = Image.open(item["png"])
            factor_x, factor_y = image.width / w, image.height / h
            for yi in range(ny):
                for xi in range(nx):
                    left = min(xi * (crop_w-40), max(0, w-crop_w))
                    top = min(yi * (crop_h-50), max(0, h-crop_h))
                    right, bottom = min(w, left+crop_w), min(h, top+crop_h)
                    path = BUILD / "diagrams" / f'{item["id"]}-tile-{yi}-{xi}.png'
                    image.crop((round(left*factor_x), round(top*factor_y), round(right*factor_x), round(bottom*factor_y))).save(path)
                    crops.append((path, right-left, bottom-top))
        else:
            crops = [(Path(item["png"]), w, h)]
        for index, (path, iw, ih) in enumerate(crops, 1):
            sec = self.doc.add_section(WD_SECTION_START.NEW_PAGE)
            usable_w, usable_h = self.page(sec, choice[0], choice[1])
            label = f'Figure {self.figure_counter}. {item["title"]}'
            if len(crops) > 1: label += f" — continued panel {index}/{len(crops)}"
            p = self.doc.add_paragraph(label, "Caption")
            if len(crops) > 1:
                note = self.doc.add_paragraph("Read panels in order. Adjacent panels overlap; together they preserve the complete original diagram.")
                note.paragraph_format.space_after = Pt(3)
                note.runs[0].font.size = Pt(9)
                usable_h -= .28
            scale = min(usable_w/iw, usable_h/ih)
            p = self.doc.add_paragraph()
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            p.paragraph_format.space_after = Pt(0)
            shape = p.add_run().add_picture(str(path), width=Inches(iw*scale), height=Inches(ih*scale))
            shape._inline.docPr.set("descr", label)
            self.layouts.append({"figure": item["id"], "panel": index, "panels": len(crops),
                                 "paper": choice[0], "landscape": choice[1], "minimum_font_pt": round(font*scale*72, 2)})
        sec = self.doc.add_section(WD_SECTION_START.NEW_PAGE)
        self.page(sec)

    def markdown(self, source, *, original=False, prefix="architecture"):
        tokens = PARSER.parse(source)
        i = 0
        figures = 0
        list_stack = []
        current = None
        skip_contents = False
        while i < len(tokens):
            t = tokens[i]
            if t.type == "heading_open":
                text = tokens[i+1].content
                level = int(t.tag[1:])
                if original and level == 1:
                    i += 3; continue
                if original and text == "Contents":
                    skip_contents = True; i += 3; continue
                if skip_contents and level == 2: skip_contents = False
                if not skip_contents:
                    target_level = max(1, level-1) if original else level
                    self.heading(text, target_level)
                i += 3; continue
            if skip_contents: i += 1; continue
            if t.type == "table_open":
                i = self.table(tokens, i, original); continue
            if t.type in ("ordered_list_open", "bullet_list_open"):
                list_stack.append({"ordered": t.type == "ordered_list_open", "value": int(t.attrGet("start") or 1), "fresh": True})
            elif t.type in ("ordered_list_close", "bullet_list_close"): list_stack.pop()
            elif t.type == "list_item_open": list_stack[-1]["fresh"] = True
            elif t.type == "paragraph_open":
                current = self.doc.add_paragraph()
                if list_stack:
                    level = len(list_stack)
                    current.paragraph_format.left_indent = Inches(.20*level)
                    current.paragraph_format.first_line_indent = Inches(-.18)
                    state = list_stack[-1]
                    if state["fresh"]:
                        marker = f'{state["value"]}. ' if state["ordered"] else "• "
                        current.add_run(marker)
                        state["value"] += 1
                        state["fresh"] = False
            elif t.type == "inline" and current is not None: self.inline(current, t)
            elif t.type == "paragraph_close": current = None
            elif t.type == "fence":
                if t.info.strip() == "mermaid":
                    figures += 1
                    self.figure(self.by_id[f"{prefix}-{figures:02}"])
                    if original and figures == 5:
                        self.heading("Reading the full sequence in smaller steps", 2)
                        self.doc.add_paragraph("The preceding continued figure preserves the complete sequence. The following four companion panels explain the same lifecycle in smaller pieces; they are reading aids, not additional runtime components.")
                        for index in range(1, 5): self.figure(self.by_id[f"detail-{index:02}"])
                else:
                    p = self.doc.add_paragraph(t.content.rstrip(), "Code Block")
                    p._p.get_or_add_pPr().append(elem("w:shd", fill="F0F4F8"))
            i += 1

    def build(self):
        self.cover()
        self.markdown((ROOT / "docs/tooling/reading-guide.md").read_text(encoding="utf-8"))
        self.contents()
        self.markdown((ROOT / "ARCHITECTURE.md").read_text(encoding="utf-8"), original=True)
        self.heading("Word edition notes", 1)
        self.doc.add_paragraph("This edition preserves all source reference sections, tables, code examples, decision records, and architecture diagrams. The onboarding guide and four companion panels are additional reading aids. Diagrams are embedded—not external images—so the document can be shared without its build folder.")
        self.doc.add_paragraph("Repository source links resolve relative to docs/. When sharing the Word file alone, give the recipient the repository too. External references remain clickable. The Markdown verification note describes the original source audit; this Word edition is separately checked for tables, images, links, and pagination.")
        output = ROOT / "docs/RepoPilot_Developer_Knowledge_Base.docx"
        self.doc.save(output)
        report = {"output": str(output), "source_tables": self.original_tables,
                  "total_tables": self.table_counter, "figures": self.figure_counter,
                  "image_panels": len(self.layouts), "layouts": self.layouts}
        (BUILD / "word-build-report.json").write_text(json.dumps(report, indent=2))
        print(json.dumps({k: v for k, v in report.items() if k != "layouts"}, indent=2))


if __name__ == "__main__":
    Builder().build()
