"""把 briefing.md 导出成 Word。[F编号] 换成来源序号，文末列网址。不调模型。

    PYTHONPATH=. python -m src.briefing_flow.export outputs_v2/<case>/<run> --title "ID. AURA L5: launch briefing"
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.opc.constants import RELATIONSHIP_TYPE
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

from .models import Fact

_REFS = re.compile(r"\s*(?:\[F\d+\]\s*)+")
_INLINE = re.compile(r"(\*\*.+?\*\*|\[[\d, ]+\]|\[calc\])")
NOTE = "Independent analysis from public sources, generated automatically. Not affiliated with any company mentioned. [calc] marks figures calculated by code."


class Sources:
    """按出现顺序给网址编号。同一网址只列一次。到手价这类算出来的数标 [calc]。"""

    def __init__(self, facts: list[Fact]):
        self.facts, self.urls = facts, []

    def cite(self, text: str) -> str:
        def one(m: re.Match) -> str:
            nums, calc = [], False
            for n in map(int, re.findall(r"F(\d+)", m.group(0))):
                if not 1 <= n <= len(self.facts):
                    continue
                f = self.facts[n - 1]
                if f.kind == "computed":
                    calc = True
                    continue
                if f.source_url not in self.urls:
                    self.urls.append(f.source_url)
                nums.append(self.urls.index(f.source_url) + 1)
            marks = (f" [{', '.join(map(str, sorted(set(nums))))}]" if nums else "") + (" [calc]" if calc else "")
            return marks + (" " if m.group(0)[-1].isspace() else "")
        return _REFS.sub(one, text).strip()


def _runs(par, text: str, size: float | None = None) -> None:
    for part in filter(None, _INLINE.split(text)):
        bold = part.startswith("**") and part.endswith("**")
        run = par.add_run(part[2:-2] if bold else part)
        run.bold = bold or None
        if size:
            run.font.size = Pt(size)
        if re.fullmatch(r"\[[\d, ]+\]|\[calc\]", part):
            run.font.size, run.font.color.rgb = Pt(7.5), RGBColor(0x6B, 0x72, 0x80)


def _shade(cell, fill: str) -> None:
    el = OxmlElement("w:shd")
    el.set(qn("w:val"), "clear"); el.set(qn("w:color"), "auto"); el.set(qn("w:fill"), fill)
    cell._tc.get_or_add_tcPr().append(el)


def _table(doc, lines: list[str], src: Sources) -> None:
    rows = [[c.strip() for c in ln.strip().strip("|").split("|")] for ln in lines]
    rows = [r for r in rows if not all(re.fullmatch(r":?-+:?", c) for c in r)]
    t = doc.add_table(rows=len(rows), cols=len(rows[0]))
    t.style = "Table Grid"
    for i, r in enumerate(rows):
        for j, c in enumerate(r[:len(rows[0])]):
            cell = t.cell(i, j)
            par = cell.paragraphs[0]
            par.paragraph_format.space_after = Pt(0)
            _runs(par, f"**{src.cite(c)}**" if c and i == 0 else src.cite(c), 8.5)
            if i == 0:
                _shade(cell, "E8EEF5")
        no_split = OxmlElement("w:cantSplit")
        t.rows[i]._tr.get_or_add_trPr().append(no_split)
    head = OxmlElement("w:tblHeader")
    t.rows[0]._tr.get_or_add_trPr().append(head)
    doc.add_paragraph().paragraph_format.space_after = Pt(2)


def _link(par, url: str) -> None:
    rid = par.part.relate_to(url, RELATIONSHIP_TYPE.HYPERLINK, is_external=True)
    h = OxmlElement("w:hyperlink"); h.set(qn("r:id"), rid)
    run = par.add_run(re.sub(r"^https?://(www\.)?", "", url))
    run.font.size, run.font.color.rgb = Pt(7.5), RGBColor(0x1D, 0x4E, 0xD8)
    h.append(run._r); par._p.append(h)


def to_docx(markdown: str, facts: list[Fact], out: Path, title: str) -> None:
    doc = Document()
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Cm(21), Cm(29.7)
    sec.left_margin = sec.right_margin = sec.top_margin = sec.bottom_margin = Cm(1.9)
    for name, size in (("Normal", 10.5), ("Title", 18), ("Heading 1", 13), ("List Bullet", 10.5), ("List Number", 10.5)):
        st = doc.styles[name]
        st.font.name, st.font.size = "Arial", Pt(size)
        fonts = st.element.get_or_add_rPr().get_or_add_rFonts()
        for a in ("w:asciiTheme", "w:hAnsiTheme", "w:eastAsiaTheme", "w:cstheme"):
            fonts.attrib.pop(qn(a), None)
        fonts.set(qn("w:hAnsi"), "Arial"); fonts.set(qn("w:eastAsia"), "Microsoft YaHei")
        st.paragraph_format.space_after = Pt(5)
        if name in ("Title", "Heading 1"):
            st.font.color.rgb, st.font.bold = RGBColor(0x0F, 0x2A, 0x47), True
    doc.add_paragraph(title, style="Title").alignment = WD_ALIGN_PARAGRAPH.LEFT
    _runs(doc.add_paragraph(), NOTE, 8.5)

    src, buf = Sources(facts), []
    for line in [*markdown.splitlines(), ""]:
        if line.lstrip().startswith("|"):
            buf.append(line)
            continue
        if buf:
            _table(doc, buf, src)
            buf = []
        text = line.strip()
        if not text:
            continue
        if text.startswith("#"):
            doc.add_paragraph(text.lstrip("# "), style="Heading 1")
        elif m := re.match(r"(?:[-*]|\d+[.)])\s+(.*)", text):
            _runs(doc.add_paragraph(style="List Bullet"), src.cite(m.group(1)))
        else:
            _runs(doc.add_paragraph(), src.cite(text))
    doc.add_paragraph("Sources", style="Heading 1")
    for i, url in enumerate(src.urls, 1):
        par = doc.add_paragraph()
        par.paragraph_format.space_after = Pt(1)
        _runs(par, f"[{i}] ")
        _link(par, url)
    doc.save(str(out))


def export_run(run_dir: Path, title: str) -> Path:
    facts = [Fact(**x) for x in json.loads((run_dir / "verified_facts.json").read_text(encoding="utf-8"))]
    out = run_dir / "briefing.docx"
    to_docx((run_dir / "briefing.md").read_text(encoding="utf-8"), facts, out, title)
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("run")
    ap.add_argument("--title", required=True)
    a = ap.parse_args()
    print(export_run(Path(a.run), a.title))
