"""Word, PowerPoint and Excel for the agent: create, fill templates (layouts), restyle and read.

The tools write real .docx, .pptx and .xlsx files into the documents folder (Settings > Documents,
inside your allowed folders) and read files from there or from your allowed folders, as Markdown.

* create: ``create_word_document`` (Markdown body), ``create_presentation`` (content, section,
  two-column and table slides, on an optional design deck), ``create_spreadsheet`` (sheets of rows,
  formulas, number formats).
* layouts: ``describe_template`` lists a template's fill points; ``fill_document_template``,
  ``fill_presentation_template`` and ``fill_spreadsheet_template`` fill them, checking the fit;
  ``restyle_presentation`` rebuilds a deck on another design.
* read: ``read_document`` returns any .docx, .pptx or .xlsx as Markdown;
  ``read_presentation_text`` and ``rewrite_presentation_text`` edit or translate a deck in place.

Needs ``python-docx``, ``python-pptx`` and ``openpyxl`` (``pip install 'localcua[office]'``).
"""

from __future__ import annotations

import re
import unicodedata
import urllib.parse
from collections import Counter
from pathlib import Path

MAX_EXTRACT_CHARS = 32_000      # what one document may add to the prompt (~8k tokens)
TEXT_EXTENSIONS = {".txt", ".md", ".csv", ".tsv", ".json", ".py", ".js", ".ts", ".html", ".xml", ".yaml",
                   ".yml", ".log", ".sql", ".sh", ".toml", ".ini"}


class Workspace:
    """Where documents are written (``outputs``) and found: by name in the documents folder and the
    allowed folders, or by a path inside the allowed folders (``resolve`` says which paths are)."""

    def __init__(self, outputs: Path, search: tuple = (), resolve=None):
        self.outputs = Path(outputs).expanduser()
        self.search = [Path(p).expanduser() for p in search]
        self._resolve = resolve
        self.outputs.mkdir(parents=True, exist_ok=True)

    @property
    def uploads(self) -> Path:  # where files to work from are looked up first: the documents folder
        return self.outputs

    @property
    def web(self) -> Path:  # images saved from web pages (with sources.json); not used by localcua
        return self.outputs / ".web"

    def _dirs(self) -> list:
        return list(dict.fromkeys([self.outputs, *self.search]))

    def find(self, name: str) -> Path | None:
        raw = str(name or "").strip()
        if not raw:
            return None
        if raw.startswith(("/", "~")):  # a full path: only inside the allowed folders
            p = self._resolve(raw) if self._resolve else Path(raw).expanduser().resolve()
            return p if p is not None and p.is_file() else None
        raw = Path(raw).name  # anything else is a name: no relative directories, ever
        for cand in dict.fromkeys((raw, safe_name(raw))):
            for d in self._dirs():
                if cand and (d / cand).is_file():
                    return d / cand
        # the model often gets a copy's number wrong ("x (6).pptx" for "x (5).pptx"): the same name without
        # the copy number and case, the newest such file
        want = _base_name(raw)
        if not want:
            return None
        hits = [p for d in self._dirs() if d.is_dir() for p in d.iterdir()
                if p.is_file() and p.suffix.lower() == Path(raw).suffix.lower() and _base_name(p.name) == want]
        return max(hits, key=lambda p: p.stat().st_mtime) if hits else None


def _base_name(name: str) -> str:
    """A file name without its copy number, extension and case: "Team Template (5).pptx" -> "team template"."""
    stem = Path(str(name or "")).stem
    return re.sub(r"[\s_]*\(\d+\)$", "", stem).strip().lower().replace("_", " ")


def name_chars(text: str, keep: str = "") -> str:
    """Letters, digits, ``_`` and ``keep`` stay; each run of anything else becomes one ``_``.

    Like ``re.sub(r"[^\\w...]+", "_", text)``, but combining marks stay too: ``\\w`` excludes them, so
    scripts such as Devanagari or Thai would lose their vowel signs. The zero-width
    joiners (U+200C, U+200D) some scripts use also stay."""
    out = "".join(c if c.isalnum() or c == "_" or c in keep or c in "\u200c\u200d"
                  or unicodedata.category(c).startswith("M") else "\0" for c in text)
    return re.sub("\0+", "_", out)


def safe_name(name: str, ext: str | None = None) -> str:
    """A plain file name: no directories, no odd characters, the right extension."""
    base = Path(str(name)).name.strip() or "document"
    base = name_chars(base, ".-() ").strip(" .") or "document"
    if ext and not base.lower().endswith(ext):
        base = re.sub(r"\.(docx|pptx|xlsx|doc|ppt|xls|md|txt|csv)$", "", base, flags=re.I) + ext
    return base[:120]


def find_design(ws: "Workspace", name: str, styles: dict | None = None) -> Path | None:
    """A file the user has or the agent made, or else the template of a style in ``styles``."""
    found = ws.find(name)
    if found is not None:
        return found
    exact = Path(str(name or "")).name
    if not exact:
        return None
    for st in (styles or {}).values():
        t = getattr(st, "template", None)
        if t and (Path(t).name in (exact, safe_name(exact)) or _base_name(Path(t).name) == _base_name(exact)):
            return Path(t)
    return None


def unique_path(folder: Path, name: str) -> Path:
    p = folder / name
    stem, suffix, i = p.stem, p.suffix, 2
    while p.exists():
        p = folder / f"{stem} ({i}){suffix}"
        i += 1
    return p


# ----------------------------------------------------------------------------- tool specs

TOOLS = {
    "word": {
        "type": "function",
        "function": {
            "name": "create_word_document",
            "description": ("Create a Word .docx file. Write the body as Markdown: # / ## / ### headings, "
                            "paragraphs, - bullet and 1. numbered lists, **bold**, *italic*, `code`, "
                            "``` code blocks, | pipe | tables |, a line with just <pagebreak> for a new page, and "
                            "![caption](image.png) on its own line for an image (an image file by name or path, from the "
                            "documents folder or an allowed folder)."),
            "parameters": {
                "type": "object",
                "properties": {
                    "filename": {"type": "string", "description": "file name, e.g. report.docx"},
                    "title": {"type": "string", "description": "document title"},
                    "content": {"type": "string", "description": "the body in Markdown"},
                },
                "required": ["filename", "content"],
            },
        },
    },
    "powerpoint": {
        "type": "function",
        "function": {
            "name": "create_presentation",
            "description": ("Create a PowerPoint .pptx deck: a title slide, then one slide per item. Layouts: "
                            "'content' (title + bullets; prefix a bullet with two spaces to indent it), "
                            "'section' (a divider: title + one line), 'two_column' (title + left and right "
                            "bullet lists), 'table' (title + a table). Any slide can have an image (by name) and speaker "
                            "notes; web images get a source credit automatically."),
            "parameters": {
                "type": "object",
                "properties": {
                    "filename": {"type": "string", "description": "file name, e.g. deck.pptx"},
                    "append_to": {"type": "string", "description": "a deck you created earlier in this chat: add "
                                  "these slides to its end instead of starting a new deck (title is then ignored)"},
                    "design": {"type": "string", "description": "a .pptx template or theme to build the "
                               "deck on (its masters, layouts, fonts and colours are used)"},
                    "title": {"type": "string", "description": "deck title (title slide)"},
                    "subtitle": {"type": "string", "description": "title slide subtitle"},
                    "slides": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "layout": {"type": "string", "enum": ["content", "section", "two_column", "table"]},
                                "title": {"type": "string"},
                                "bullets": {"type": "array", "items": {"type": "string"}},
                                "left": {"type": "array", "items": {"type": "string"},
                                         "description": "two_column: left bullets"},
                                "right": {"type": "array", "items": {"type": "string"},
                                          "description": "two_column: right bullets"},
                                "table": {"type": "array", "items": {"type": "array"},
                                          "description": "table layout: rows, the first is the header"},
                                "image": {"type": "string", "description": "an image file by name or "
                                          "path: beside the bullets, or full-width without bullets"},
                                "image_caption": {"type": "string"},
                                "notes": {"type": "string"},
                            },
                            "required": ["title"],
                        },
                    },
                },
                "required": ["filename", "title", "slides"],
            },
        },
    },
    "excel": {
        "type": "function",
        "function": {
            "name": "create_spreadsheet",
            "description": ("Create an Excel .xlsx workbook. Each sheet is a list of rows; the first row is "
                            "the header. Cells may be numbers, text, or formulas starting with = (e.g. "
                            "=SUM(B2:B10)). Optional per sheet: number_formats by column letter (e.g. "
                            "{\"B\": \"$#,##0\", \"C\": \"0.0%\"})."),
            "parameters": {
                "type": "object",
                "properties": {
                    "filename": {"type": "string", "description": "file name, e.g. budget.xlsx"},
                    "sheets": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "name": {"type": "string"},
                                "rows": {"type": "array", "items": {"type": "array"}},
                                "number_formats": {"type": "object"},
                                "images": {"type": "array", "items": {"type": "object", "properties": {
                                    "image": {"type": "string"}, "cell": {"type": "string"}}},
                                    "description": "images by name, each anchored at a cell like \"F2\""},
                            },
                            "required": ["name", "rows"],
                        },
                    },
                },
                "required": ["filename", "sheets"],
            },
        },
    },
}

def _fn(name, description, properties, required):
    return {"type": "function", "function": {"name": name, "description": description,
                                             "parameters": {"type": "object", "properties": properties,
                                                            "required": required}}}


DESCRIBE_TEMPLATE = _fn(
    "describe_template",
    "List the fill points of a Word, PowerPoint or Excel template ({{fields}}, sections, input cells, "
    "tables; for a deck, every layout family by its slot names), to fill it with the matching fill_*_template tool. "
    "For a deck, find=<word> (e.g. image, table, quote, two) gives the matching layouts with their capacities.",
    {"filename": {"type": "string"}, "find": {"type": "string", "description": "deck layouts: a word in the id or slots"}},
    ["filename"])

EXTRA_TOOLS = {
    "word": [
        _fn("fill_document_template",
            "Fill a Word template: values for its {{fields}} and content controls, and Markdown for its "
            "sections (by heading text). The template's own formatting, headers and footers are kept; anything "
            "left unfilled is reported.",
            {"template": {"type": "string"}, "filename": {"type": "string"},
             "fields": {"type": "object", "description": "{field name: text}"},
             "sections": {"type": "object", "description": "{heading text: markdown}"}},
            ["template", "filename"]),
    ],
    "excel": [
        _fn("fill_spreadsheet_template",
            "Fill an Excel template: values for its input cells (by label, \"Sheet!B3\", {{field}} or named "
            "range) and rows for its tables (by table name). Formulas and styles are kept; tables grow to fit.",
            {"template": {"type": "string"}, "filename": {"type": "string"},
             "cells": {"type": "object"}, "tables": {"type": "object", "description": "{table name: [[row values]]}"}},
            ["template", "filename"]),
    ],
    "powerpoint": [
        _fn("fill_presentation_template",
            "Fill a PowerPoint template slide by slide: each slide names a layout id from the template's "
            "fill guide and gives text (or a list of bullets) for its slots, image names for image slots, rows for "
            "table slots, and optional notes. Code checks the fit and fixes overflow. To build a long deck in "
            "parts, fill the first slides, then call again with append_to set to the file it created.",
            {"template": {"type": "string"}, "filename": {"type": "string"},
             "append_to": {"type": "string", "description": "a deck filled earlier from this template: add slides to it"},
             "slides": {"type": "array", "items": {"type": "object"}}},
            ["template", "filename", "slides"]),
        _fn("restyle_presentation",
            "Rebuild an existing deck on another design: the theme, fonts and layouts of `design` (another "
            "deck). Titles, bullets, tables and speaker notes are kept; pictures and charts are not.",
            {"filename": {"type": "string", "description": "the deck to restyle"},
             "design": {"type": "string", "description": "a .pptx whose design to use (optional)"},
             "new_filename": {"type": "string"}},
            ["filename"]),
        _fn("read_presentation_text",
            "List every piece of text in a deck (titles, bullets, table cells, speaker notes) with an id like "
            "[3.2], to edit or translate it with rewrite_presentation_text.",
            {"filename": {"type": "string"}}, ["filename"]),
        _fn("rewrite_presentation_text",
            "Write new text into a copy of a deck, keeping its design exactly (layouts, fonts, colours, "
            "pictures): give the new text for each id from read_presentation_text. Use it to translate a deck, "
            "fix wording or shorten it. Ids you leave out keep their text.",
            {"filename": {"type": "string"}, "new_filename": {"type": "string"},
             "segments": {"type": "object", "description": "{\"3.2\": \"new text\", ...}"}},
            ["filename", "new_filename", "segments"]),
    ],
}
READ_TOOL = {
    "type": "function",
    "function": {
        "name": "read_document",
        "description": "Read a .docx, .pptx or .xlsx file, by name or path, as Markdown.",
        "parameters": {
            "type": "object",
            "properties": {"filename": {"type": "string"}},
            "required": ["filename"],
        },
    },
}

SKILLS = {"word": "Word (.docx)", "powerpoint": "PowerPoint (.pptx)", "excel": "Excel (.xlsx)"}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".bmp"}
DOC_SKILLS = ("word", "powerpoint", "excel")
EXTENSIONS = {".docx": "word", ".pptx": "powerpoint", ".xlsx": "excel"}
TOOL_KIND = {"create_word_document": "word", "create_presentation": "powerpoint", "create_spreadsheet": "excel",
             "restyle_presentation": "powerpoint", "rewrite_presentation_text": "powerpoint"}


def tool_specs() -> list[dict]:
    """Every document tool, as OpenAI function schemas."""
    out = []
    for kind in DOC_SKILLS:
        out += [TOOLS[kind]] + EXTRA_TOOLS.get(kind, [])
    return out + [READ_TOOL, DESCRIBE_TEMPLATE]


# ----------------------------------------------------------------------------- create

def _image(ws: Workspace, name: str) -> tuple[Path, dict]:
    """An image by name or path, and what is known about it."""
    import json

    p = ws.find(str(name or ""))
    if p is None or p.suffix.lower() not in IMAGE_EXTENSIONS:
        raise ValueError(f"no image named {name!r} (use an image file in the documents folder or an allowed folder)")
    info = {}
    src = ws.web / "sources.json"
    if p.parent == ws.web and src.is_file():
        try:
            info = json.loads(src.read_text()).get(p.name, {})
        except (OSError, ValueError):
            info = {}
    return p, info


def _credit(info: dict, caption: str | None) -> str:
    text = (caption or info.get("caption") or info.get("alt") or "").strip()
    host = urllib.parse.urlsplit(info.get("page") or info.get("source") or "").hostname if info else None
    if host:
        text = f"{text} · Source: {host}" if text else f"Source: {host}"
    return text


def _fit(img_w: int, img_h: int, left: int, top: int, width: int, height: int) -> tuple[int, int, int, int]:
    scale = min(width / img_w, height / img_h)
    w, h = int(img_w * scale), int(img_h * scale)
    return left + (width - w) // 2, top + (height - h) // 2, w, h


def _inline_runs(paragraph, text: str, font: str | None = None):
    """Add **bold**, *italic* and `code` runs to a python-docx paragraph."""
    for part in re.split(r"(\*\*[^*]+\*\*|\*[^*]+\*|`[^`]+`)", text):
        if not part:
            continue
        if part.startswith("**") and part.endswith("**") and len(part) > 4:
            run = paragraph.add_run(part[2:-2])
            run.bold = True
        elif part.startswith("`") and part.endswith("`") and len(part) > 2:
            run = paragraph.add_run(part[1:-1])
            run.font.name = "Menlo"
            continue
        elif part.startswith("*") and part.endswith("*") and len(part) > 2:
            run = paragraph.add_run(part[1:-1])
            run.italic = True
        else:
            run = paragraph.add_run(part)
        if font:
            run.font.name = font


def _rgb(hex_color: str | None):
    if not hex_color or not re.fullmatch(r"#?[0-9A-Fa-f]{6}", hex_color):
        return None
    from docx.shared import RGBColor

    return RGBColor.from_string(hex_color.lstrip("#").upper())


def _docx_style(doc, name: str):
    try:
        return doc.styles[name]
    except KeyError:
        return None


def _clear_docx_body(doc) -> None:
    """Keep a template's styles, headers, footers and page setup; drop its content."""
    from docx.oxml.ns import qn

    body = doc.element.body
    for el in list(body):
        if el.tag != qn("w:sectPr"):
            body.remove(el)


def _md_into(doc, ws: Workspace, content: str, body_font: str | None = None, title: str | None = None) -> tuple[int, int]:
    """Append Markdown to a python-docx Document: headings, paragraphs, lists, bold/italic/code, code
    blocks, pipe tables, <pagebreak> and ![caption](image) lines. Returns (tables, images) added."""
    from docx.enum.text import WD_BREAK
    from docx.shared import Pt

    def heading(text, level):
        if _docx_style(doc, "Title" if level == 0 else f"Heading {level}") is not None:
            doc.add_heading(text, level=level)
        else:                                   # a template without heading styles
            run = doc.add_paragraph().add_run(text)
            run.bold, run.font.size = True, Pt({0: 22, 1: 16, 2: 13}.get(level, 12))

    def para(style_name, text, fallback_prefix=""):
        p = doc.add_paragraph(style=style_name) if _docx_style(doc, style_name) is not None else doc.add_paragraph()
        _inline_runs(p, (fallback_prefix if _docx_style(doc, style_name) is None else "") + text, body_font)

    lines = str(content).replace("\r\n", "\n").split("\n")
    if title:
        heading(title, 0)
        # models often repeat the title as the body's first heading
        first = next((k for k, ln in enumerate(lines) if ln.strip()), None)
        if first is not None and re.sub(r"^#+\s*", "", lines[first].strip()).strip().lower() == title.strip().lower() \
                and lines[first].lstrip().startswith("#"):
            lines = lines[first + 1:]
    i, n_tables, in_code, code, n_images = 0, 0, False, [], 0
    while i < len(lines):
        line = lines[i]
        if line.strip().startswith("```"):
            if in_code:
                p = doc.add_paragraph()
                run = p.add_run("\n".join(code))
                run.font.name, run.font.size = "Menlo", Pt(9)
                code, in_code = [], False
            else:
                in_code = True
            i += 1
            continue
        if in_code:
            code.append(line)
            i += 1
            continue
        s = line.strip()
        if s.lower() in ("<pagebreak>", "<page break>", "\\pagebreak"):
            doc.add_paragraph().add_run().add_break(WD_BREAK.PAGE)
            i += 1
            continue
        if s.startswith("|") and i + 1 < len(lines) and re.match(r"^\s*\|?\s*:?-{2,}", lines[i + 1]):
            header = [c.strip() for c in s.strip("|").split("|")]
            rows, i = [], i + 2
            while i < len(lines) and lines[i].strip().startswith("|"):
                rows.append([c.strip() for c in lines[i].strip().strip("|").split("|")])
                i += 1
            table = doc.add_table(rows=1 + len(rows), cols=len(header))
            if _docx_style(doc, "Table Grid") is not None:
                table.style = "Table Grid"
            for j, h in enumerate(header):
                cell = table.rows[0].cells[j]
                cell.text = ""
                cell.paragraphs[0].add_run(re.sub(r"\*\*(.+?)\*\*", r"\1", h)).bold = True
            for r, row in enumerate(rows, start=1):
                for j in range(len(header)):
                    cell = table.rows[r].cells[j]
                    cell.text = ""
                    _inline_runs(cell.paragraphs[0], row[j] if j < len(row) else "", body_font)
            n_tables += 1
            continue
        im = re.fullmatch(r"!\[([^\]]*)\]\(([^)]+)\)", s)
        if im:
            from docx.shared import Emu

            path, info = _image(ws, im.group(2).strip())
            sec = doc.sections[-1]
            usable = (sec.page_width or Emu(7772400)) - (sec.left_margin or 0) - (sec.right_margin or 0)
            doc.add_picture(str(path), width=min(usable, Emu(int(6.0 * 914400))))
            credit = _credit(info, im.group(1))
            if credit:
                cap = doc.add_paragraph()
                run = cap.add_run(credit)
                run.italic, run.font.size = True, Pt(9)
            n_images += 1
            i += 1
            continue
        m = re.match(r"^(#{1,6})\s+(.*)", s)
        if m:
            heading(m.group(2).strip(), min(len(m.group(1)), 4))
        elif re.match(r"^[-*+]\s+", s):
            indent = len(line) - len(line.lstrip())
            para("List Bullet 2" if indent >= 2 and _docx_style(doc, "List Bullet 2") is not None else "List Bullet",
                 re.sub(r"^[-*+]\s+", "", s), "• ")
        elif re.match(r"^\d+[.)]\s+", s):
            para("List Number", re.sub(r"^\d+[.)]\s+", "", s), re.match(r"^\d+[.)]\s+", s).group(0))
        elif s:
            _inline_runs(doc.add_paragraph(), s, body_font)
        i += 1
    return n_tables, n_images


def create_word_document(ws: Workspace, filename: str, content: str, title: str | None = None, style=None) -> dict:
    from docx import Document
    template = getattr(style, "template", None)
    doc = Document(str(template)) if template else Document()
    if template:
        _clear_docx_body(doc)
    elif style is not None:   # no template: apply the style's fonts and colour to the default styles
        if style.body_font:
            doc.styles["Normal"].font.name = style.body_font
        for n in ("Title", "Heading 1", "Heading 2", "Heading 3"):
            st = _docx_style(doc, n)
            if st is None:
                continue
            if style.heading_font:
                st.font.name = style.heading_font
            if _rgb(style.accent):
                st.font.color.rgb = _rgb(style.accent)
    body_font = None if template else getattr(style, "body_font", None)

    n_tables, n_images = _md_into(doc, ws, content, body_font, title)
    path = unique_path(ws.outputs, safe_name(filename, ".docx"))
    doc.save(path)
    words = len(re.findall(r"\w+", str(content)))
    base = f" on {Path(template).name}" if template else ""
    pics = f", {n_images} image(s)" if n_images else ""
    return {"file": path.name, "summary": f"Created {path.name}{base}: {words} words, {n_tables} table(s){pics}."}


# --- PowerPoint

WIDE = (12192000, 6858000)          # 13.333 x 7.5 in (16:9)


def _widescreen(prs) -> None:
    """The default template is 4:3; make it 16:9 and stretch its placeholders to the new width."""
    sx = WIDE[0] / prs.slide_width
    if abs(sx - 1) < 1e-3:
        return
    groups = [list(lay.placeholders) for lay in prs.slide_layouts] + [list(prs.slide_master.placeholders)]
    for shapes in groups:
        for sh in shapes:
            # A layout placeholder without its own xfrm inherits the master's position, which is stretched
            # below. Setting left/width on it would write an xfrm with y=0 and cy=0 (python-pptx fills the
            # missing values with zeros) and collapse the box to the top of the slide.
            if sh._element.xfrm is None:
                continue
            if sh.left is not None and sh.width is not None:
                sh.left, sh.width = int(sh.left * sx), int(sh.width * sx)
    prs.slide_width, prs.slide_height = WIDE


def _clear_slides(prs) -> None:
    """Keep a template's theme, masters and layouts; drop its slides."""
    ids = prs.slides._sldIdLst
    for sld in list(ids):
        prs.part.drop_rel(sld.rId)
        ids.remove(sld)


LAYOUT_WORDS = {   # kind: (words that suggest it, words that rule it out), matched in lower-case layout names
    "title": (("title slide", "cover", "title"), ("section", "divider", "quote", "end", "closing", "agenda", "blank",
                                                  "title only", "content", "text")),
    "content": (("title and content", "content", "standard", "basic text", "text slide", "body", "bullet", "text"),
                ("title slide", "section", "divider", "quote", "blank", "end", "closing", "col", "agenda", "picture",
                 "image", "photo", "chart", "graphic", "cover", "title only")),
    "section": (("section", "divider", "chapter"), ("quote", "title slide")),
    "two": (("two content", "comparison", "2 col", "two col", "two-col"), ("3 col", "three", "4 col")),
    "title_only": (("title only", "headline only", "title-only"), ("title slide", "section", "divider", "blank",
                                                                   "quote")),
}


def _find_layout(prs, kind: str):
    """The best layout for a kind of slide. Templates name their layouts freely ("Plain Text Page -
    Light", "Chapter Break, Navy", "Words or picture - 2 col"), so names are scored by keywords and
    checked against the placeholders each layout actually has; the first best one wins."""
    from pptx.enum.shapes import PP_PLACEHOLDER as P

    good, bad = LAYOUT_WORDS[kind]
    bodies = (P.BODY, P.OBJECT)

    def score(lay):
        name = (lay.name or "").strip().lower()
        sc = 100 if name in good else 40 if any(g in name for g in good) else 0
        if any(x in name for x in bad):
            sc -= 60
        types = [ph.placeholder_format.type for ph in lay.placeholders]
        n_body = sum(t in bodies for t in types)
        titled = P.TITLE in types or P.CENTER_TITLE in types
        sc += {"title": 30 if P.CENTER_TITLE in types else 10 if titled else -40,
               "content": (30 if n_body == 1 else -10 if n_body > 1 else -40) if titled else -50,
               "section": 10 if titled else -40,
               "two": (30 if n_body >= 2 else -40) if titled else -50,
               "title_only": (30 if n_body == 0 else -20) if titled else -50}[kind]
        return sc

    layouts = list(prs.slide_layouts)
    best = max(layouts, key=score)                 # max keeps the first of equal scores
    if score(best) < 0:
        if kind == "title_only":
            return _find_layout(prs, "content")
        return layouts[0 if kind == "title" else min(1, len(layouts) - 1)]
    return best


def _add_table(prs, slide, rows) -> None:
    """A table under the title, sized to the slide; empty body placeholders are removed."""
    from pptx.util import Pt

    rows = [r if isinstance(r, list) else [r] for r in rows if r is not None][:30]
    if not rows:
        return
    ncols = max(len(r) for r in rows) or 1
    t = slide.shapes.title
    W, H = prs.slide_width, prs.slide_height
    left = t.left if t is not None and t.left is not None else int(W * 0.06)
    width = t.width if t is not None and t.width is not None else int(W * 0.88)
    top = int(t.top + t.height + H * 0.02) if t is not None and t.top is not None else int(H * 0.22)
    height = max(int(H * 0.1), min(int(H * 0.92) - top, int(Pt(30) * len(rows))))
    table = slide.shapes.add_table(len(rows), ncols, left, top, width, height).table
    size = Pt(14 if len(rows) <= 8 else 11)
    for r, row in enumerate(rows):
        for c in range(ncols):
            cell = table.cell(r, c)
            cell.text = "" if c >= len(row) or row[c] is None else str(row[c])
            for para in cell.text_frame.paragraphs:
                for run in para.runs:
                    run.font.size = size
    for ph in _bodies(slide):
        if not ph.text_frame.text.strip():
            ph._element.getparent().remove(ph._element)


def _bodies(slide):
    from pptx.enum.shapes import PP_PLACEHOLDER as P

    skip = {P.TITLE, P.CENTER_TITLE, P.DATE, P.FOOTER, P.SLIDE_NUMBER, P.PICTURE}
    return [ph for ph in slide.placeholders if ph.placeholder_format.type not in skip and ph.has_text_frame]


def _fill(frame, bullets, style, base_size=None):
    from pptx.util import Pt

    k = 0
    for b in bullets:
        text = str(b)
        if not text.strip():
            continue
        level = min((len(text) - len(text.lstrip(" "))) // 2, 4)
        text = re.sub(r"^\s*[-*•]\s*", "", text).strip()
        p = frame.paragraphs[0] if k == 0 else frame.add_paragraph()
        p.text, p.level = text, level
        for run in p.runs:
            if base_size:
                run.font.size = Pt(base_size if level == 0 else base_size - 4)
            if style is not None and style.body_font:
                run.font.name = style.body_font
        k += 1


def _style_title(shape, style):
    if style is None or shape is None or not shape.has_text_frame:
        return
    from pptx.dml.color import RGBColor

    for p in shape.text_frame.paragraphs:
        for r in p.runs:
            if style.heading_font:
                r.font.name = style.heading_font
            if style.accent and re.fullmatch(r"#?[0-9A-Fa-f]{6}", style.accent):
                r.font.color.rgb = RGBColor.from_string(style.accent.lstrip("#").upper())


def create_presentation(ws: Workspace, filename: str, title: str, slides: list, subtitle: str | None = None,
                        style=None, append_to: str | None = None) -> dict:
    """A new deck (title slide + one slide per item), or, with ``append_to``, more slides at the end of
    a deck created earlier (so a long deck can be built a few slides per call)."""
    from pptx import Presentation

    template = getattr(style, "template", None)
    target = _own_deck(ws, append_to) if append_to else None
    if target is not None:
        prs = Presentation(str(target))
        look, size = _deck_look(prs)         # match the slides already there, whatever this call passes
    elif template:
        prs = Presentation(str(template))
        _clear_slides(prs)
        look = None                          # the template decides fonts, colours, sizes
        size = None
    else:
        prs = Presentation()
        _widescreen(prs)
        look = style
        size = 20
    if target is None:
        first = prs.slides.add_slide(_find_layout(prs, "title"))
        if first.shapes.title is not None:
            first.shapes.title.text = str(title or "")
            _style_title(first.shapes.title, look)
        subs = _bodies(first)
        if subs:
            subs[0].text_frame.text = str(subtitle or "")
    counts, n_images = Counter(), 0
    slides = list(slides or [])
    if target is None and slides and isinstance(slides[0], dict) and _repeats_title(slides[0], title):
        # the model often opens with a slide that only repeats the deck title, which the title slide shows
        if slides[0].get("notes"):
            prs.slides[0].notes_slide.notes_text_frame.text = str(slides[0]["notes"])
        slides = slides[1:]
    for item in slides:
        item = item if isinstance(item, dict) else {"title": str(item)}
        layout = str(item.get("layout") or "content").lower()
        bullets = item.get("bullets") or []
        if isinstance(bullets, str):
            bullets = [b for b in bullets.split("\n") if b.strip()]
        if item.get("table") and layout == "content" and not bullets:
            layout = "table"
        image = item.get("image")
        if image and layout == "content" and not bullets:
            layout = "image"
        kind = {"two_column": "two", "section": "section", "table": "title_only", "image": "title_only"}.get(layout, "content")
        slide = prs.slides.add_slide(_find_layout(prs, kind))
        counts[layout] += 1
        if slide.shapes.title is not None:
            slide.shapes.title.text = str(item.get("title", ""))
            _style_title(slide.shapes.title, look)
        bodies = _bodies(slide)
        if layout == "image":
            for ph in bodies:
                ph._element.getparent().remove(ph._element)
        elif kind == "title_only":
            _add_table(prs, slide, item.get("table") or [[b] for b in bullets])
        elif kind == "two" and len(bodies) >= 2:
            left = item.get("left") or bullets[:(len(bullets) + 1) // 2]
            right = item.get("right") or bullets[(len(bullets) + 1) // 2:]
            _fill(bodies[0].text_frame, left if isinstance(left, list) else [left], look, size)
            _fill(bodies[1].text_frame, right if isinstance(right, list) else [right], look, size)
        elif kind == "section":
            # a divider: title + its first bullet. Speaker notes stay in the notes: they are for the
            # presenter ("ask the class…"), not the audience. An unused box is removed.
            if bullets and bodies:
                _fill(bodies[0].text_frame, bullets[:1], look, None)
            for ph in bodies[1 if bullets else 0:]:
                ph._element.getparent().remove(ph._element)
        elif bodies:
            _fill(bodies[0].text_frame, bullets, look, size)
        if image:
            _place_image(ws, prs, slide, image, item.get("image_caption"), beside=layout != "image")
            n_images += 1
        if item.get("notes"):
            slide.notes_slide.notes_text_frame.text = str(item["notes"])
    layouts = ", ".join(f"{n} {k}" for k, n in counts.items() if k != "content")
    pics = f", {n_images} image(s)" if n_images else ""
    if target is not None:
        prs.save(target)
        return {"file": target.name, "summary": f"Added {len(slides or [])} slide(s) to {target.name}{pics}"
                                                + (f" ({layouts})" if layouts else "")
                                                + f", in the deck's existing look. {deck_outline(prs)}"}
    path = unique_path(ws.outputs, safe_name(filename, ".pptx"))
    prs.save(path)
    base = f" on {Path(template).name}" if template else " (16:9)"
    return {"file": path.name, "summary": f"Created {path.name}{base}: {len(slides or []) + 1} slides{pics}"
                                          + (f" ({layouts})." if layouts else ".")}


def _deck_look(prs) -> tuple:
    """How a deck's existing slides are formatted, so slides added later match them: (style, body size
    in pt). Fonts and colours set on the runs are read back; a deck built on a template sets none (its
    layouts decide), so none are set on the new slides either."""
    from types import SimpleNamespace

    slides = list(prs.slides)
    heading = accent = body = size = None
    title_seen = False
    for slide in slides[1:] or slides:
        t = slide.shapes.title
        if not title_seen and t is not None and t.has_text_frame:
            runs = [r for p in t.text_frame.paragraphs for r in p.runs if r.text.strip()]
            if runs:
                title_seen, heading = True, runs[0].font.name
                try:
                    accent = f"#{runs[0].font.color.rgb}" if runs[0].font.color.type is not None else None
                except AttributeError:               # a theme colour: the layout decides
                    accent = None
        if size is None:
            for ph in _bodies(slide):
                run = next((r for p in ph.text_frame.paragraphs if p.level == 0 for r in p.runs
                            if r.text.strip() and r.font.size), None)
                if run is not None:
                    size, body = int(run.font.size.pt), run.font.name
                    break
        if title_seen and size is not None:
            break
    if not (heading or accent or body):
        return None, size
    return SimpleNamespace(heading_font=heading, accent=accent, body_font=body, template=None), size


def deck_outline(prs, limit: int = 40) -> str:
    """The slide titles of a deck, numbered: shown after each step of a deck built in parts, so the
    next part continues the story without repeating a slide."""
    titles = []
    for i, slide in enumerate(prs.slides, 1):
        t = slide.shapes.title
        text = " ".join(t.text_frame.text.split()) if t is not None and t.has_text_frame else ""
        titles.append(f"{i} {text[:48] or '(no title)'}")
    more = f" · … {len(titles) - limit} more" if len(titles) > limit else ""
    return f"Slides now ({len(titles)}): " + " · ".join(titles[:limit]) + more + "."


def _own_deck(ws: Workspace, name: str) -> Path:
    """A deck the agent created (in the documents folder), to add slides to. Other files are never changed."""
    exact = Path(str(name or "")).name
    for cand in dict.fromkeys((exact, safe_name(exact, ".pptx"))):
        if cand and (ws.outputs / cand).is_file() and cand.lower().endswith(".pptx"):
            return ws.outputs / cand
    raise ValueError(f"append_to: no deck named {name!r} created in this chat (create it first)")


def _repeats_title(item: dict, title) -> bool:
    """A slide with nothing but the deck's title (and maybe notes)."""
    def norm(t):
        return "".join(c for c in str(t or "") if c.isalnum() or unicodedata.category(c).startswith("M")).casefold()
    if any(item.get(k) for k in ("bullets", "left", "right", "table", "image")):
        return False
    return bool(norm(title)) and norm(item.get("title")) == norm(title)


def _place_image(ws, prs, slide, name, caption, beside: bool) -> None:
    """The image to the right of the bullets (which shrink to the left), or filling the area under the
    title; a small source credit under it."""
    from PIL import Image
    from pptx.util import Pt

    path, info = _image(ws, name)
    with Image.open(path) as im:
        iw, ih = im.size
    W, H = prs.slide_width, prs.slide_height
    t = slide.shapes.title
    top = int(t.top + t.height + H * 0.03) if t is not None and t.top is not None else int(H * 0.2)
    left = t.left if t is not None and t.left is not None else int(W * 0.06)
    width = t.width if t is not None and t.width is not None else int(W * 0.88)
    bottom = int(H * 0.90)
    credit = _credit(info, caption)
    if beside and bottom - top < H * 0.4:
        # the title sits low, as on a divider: the picture takes the right of the slide and the title and
        # its line narrow to the left. All four sides are written: an inherited position written in part
        # becomes zero height.
        for sh in [t, *_bodies(slide)[:1]]:
            if sh is not None and None not in (sh.left, sh.top, sh.width, sh.height):
                x, y, h = sh.left, sh.top, sh.height
                sh.left, sh.top, sh.width, sh.height = x, y, max(int(width * 0.55) - (x - left), int(width * 0.3)), h
        top = int(H * 0.12)
        box = (left + int(width * 0.58), top, int(width * 0.42), bottom - top - (Pt(22) if credit else 0))
    elif beside:
        bodies = _bodies(slide)
        if bodies:
            body = bodies[0]
            body.left, body.top, body.width = left, top, int(width * 0.55)
            body.height = bottom - top
        box = (left + int(width * 0.58), top, int(width * 0.42), bottom - top - (Pt(22) if credit else 0))
    else:
        box = (left, top, width, bottom - top - (Pt(22) if credit else 0))
    x, y, w, h = _fit(iw, ih, *box)
    slide.shapes.add_picture(str(path), x, y, w, h)
    if credit:
        tb = slide.shapes.add_textbox(x, y + h + Pt(2), max(w, Pt(160)), Pt(18))
        tb.text_frame.text = credit[:160]
        for r in tb.text_frame.paragraphs[0].runs:
            r.font.size, r.font.italic = Pt(10), True


def _deck_outline(path: Path) -> tuple[str, str, list, int]:
    """An existing deck as create_presentation input: (title, subtitle, slides, pictures/charts dropped)."""
    from pptx import Presentation
    from pptx.enum.shapes import MSO_SHAPE_TYPE
    from pptx.enum.shapes import PP_PLACEHOLDER as P

    prs = Presentation(str(path))
    title = subtitle = None
    out, dropped = [], 0
    for i, slide in enumerate(prs.slides):
        t = slide.shapes.title
        ttext = t.text_frame.text.strip() if t is not None and t.has_text_frame else ""
        bodies, table = [], None
        for sh in slide.shapes:
            if t is not None and sh.shape_id == t.shape_id:
                continue
            if getattr(sh, "has_table", False) and sh.has_table:
                if table is None:
                    table = [[c.text for c in row.cells] for row in sh.table.rows]
                continue
            if sh.shape_type == MSO_SHAPE_TYPE.PICTURE or (getattr(sh, "has_chart", False) and sh.has_chart):
                dropped += 1
                continue
            if sh.has_text_frame:
                lines = []
                for para in sh.text_frame.paragraphs:
                    text = "".join(r.text for r in para.runs).strip()
                    if text:
                        lines.append("  " * para.level + text)
                if lines:
                    bodies.append(lines)
        notes = slide.notes_slide.notes_text_frame.text.strip() if slide.has_notes_slide else ""
        lname = (slide.slide_layout.name or "").lower()
        if i == 0 and title is None and ("title slide" in lname or any(
                ph.placeholder_format.type == P.CENTER_TITLE for ph in slide.placeholders)):
            title, subtitle = ttext, (bodies[0][0].strip() if bodies else "")
            continue
        item = {"title": ttext}
        if notes:
            item["notes"] = notes
        if table:
            item.update(layout="table", table=table)
        elif "section" in lname:
            item.update(layout="section", bullets=[x.strip() for x in (bodies[0] if bodies else [])][:1])
        elif len(bodies) >= 2:
            item.update(layout="two_column", left=bodies[0], right=bodies[1])
        else:
            item.update(layout="content", bullets=[x for b in bodies for x in b])
        out.append(item)
    if title is None:
        title = out.pop(0)["title"] if out else Path(path).stem
    return title, subtitle or "", out, dropped


def restyle_presentation(ws: Workspace, filename: str, design: str | None = None, new_filename: str | None = None,
                         style=None) -> dict:
    from types import SimpleNamespace

    src = ws.find(filename or "")
    if src is None or src.suffix.lower() != ".pptx":
        raise ValueError(f"no deck named {filename!r} (give its name or path, or create it first)")
    if design:
        tpl = ws.find(design)
        if tpl is None or tpl.suffix.lower() != ".pptx":
            raise ValueError(f"no deck named {design!r} to take the design from")
    elif getattr(style, "template", None) and Path(style.template).suffix.lower() == ".pptx":
        tpl = Path(style.template)
    else:
        raise ValueError("no design to apply: name a deck with the look you want as `design`")
    title, subtitle, slides, dropped = _deck_outline(src)
    out_name = new_filename or f"{src.stem} (restyled).pptx"
    r = create_presentation(ws, out_name, title, slides, subtitle,
                            style=SimpleNamespace(template=tpl, accent=None, heading_font=None, body_font=None))
    note = f" {dropped} picture(s)/chart(s) were not carried over." if dropped else ""
    return {"file": r["file"], "summary": f"Restyled {src.name} on the design of {tpl.name}: {len(slides) + 1} "
                                          f"slides in {r['file']}.{note}"}


def _deck_segments(prs) -> list:
    """(id, paragraph, kind) for every paragraph with text: titles first, then text boxes, table cells and
    speaker notes, slide by slide. read and rewrite enumerate the same way, so ids line up."""
    from pptx.enum.shapes import MSO_SHAPE_TYPE

    out = []
    for i, slide in enumerate(prs.slides, start=1):
        k = [0]
        title = slide.shapes.title

        def add(para, kind):
            if "".join(r.text for r in para.runs).strip():
                k[0] += 1
                out.append((f"{i}.{k[0]}", para, kind))

        def walk(shapes):
            for sh in sorted(shapes, key=lambda x: 0 if title is not None and x.shape_id == title.shape_id else 1):
                if sh.shape_type == MSO_SHAPE_TYPE.GROUP:
                    walk(sh.shapes)
                    continue
                if sh.has_text_frame:
                    kind = "title" if title is not None and sh.shape_id == title.shape_id else "text"
                    for para in sh.text_frame.paragraphs:
                        add(para, kind)
                if getattr(sh, "has_table", False) and sh.has_table:
                    for row in sh.table.rows:
                        for cell in row.cells:
                            for para in cell.text_frame.paragraphs:
                                add(para, "cell")

        walk(slide.shapes)
        if slide.has_notes_slide:
            for para in slide.notes_slide.notes_text_frame.paragraphs:
                add(para, "notes")
    return out


def read_presentation_text(ws: Workspace, filename: str) -> dict:
    from pptx import Presentation

    src = ws.find(filename or "")
    if src is None or src.suffix.lower() != ".pptx":
        raise ValueError(f"no deck named {filename!r}")
    segs = _deck_segments(Presentation(str(src)))
    lines = [f"Text of {src.name}: {len(segs)} pieces. Edit or translate them with rewrite_presentation_text, "
             "giving new text for each id."]
    for sid, para, kind in segs:
        tag = "" if kind == "text" else f"({kind}) "
        lines.append(f"[{sid}] {tag}{''.join(r.text for r in para.runs).strip()}")
    text = "\n".join(lines)
    if len(text) > MAX_EXTRACT_CHARS:
        text = text[:MAX_EXTRACT_CHARS] + "\n[... truncated: rewrite the first part, then read again]"
    return {"file": None, "summary": text}


def _set_paragraph_text(para, text: str) -> None:
    """Replace a paragraph's text, keeping its first run's formatting."""
    from pptx.oxml.ns import qn

    for br in para._p.findall(qn("a:br")):
        para._p.remove(br)
    runs = para.runs
    if runs:
        runs[0].text = text
        for r in runs[1:]:
            para._p.remove(r._r)
    else:
        para.text = text


def rewrite_presentation_text(ws: Workspace, filename: str, new_filename: str, segments: dict) -> dict:
    from pptx import Presentation

    src = ws.find(filename or "")
    if src is None or src.suffix.lower() != ".pptx":
        raise ValueError(f"no deck named {filename!r}")
    if not isinstance(segments, dict) or not segments:
        raise ValueError("segments must map ids from read_presentation_text to new text")
    prs = Presentation(str(src))
    by_id = {sid: para for sid, para, _ in _deck_segments(prs)}
    done, unknown = 0, []
    for sid, text in segments.items():
        para = by_id.get(str(sid).strip("[] "))
        if para is None:
            unknown.append(str(sid))
            continue
        _set_paragraph_text(para, str(text))
        done += 1
    path = unique_path(ws.outputs, safe_name(new_filename or f"{src.stem} (edited)", ".pptx"))
    prs.save(path)
    extra = f" Unknown ids (ignored): {', '.join(unknown[:10])}." if unknown else ""
    left = len(by_id) - done
    return {"file": path.name, "summary": f"Wrote {done} of {len(by_id)} text pieces into {path.name}; the design "
                                          f"is unchanged." + (f" {left} kept their original text." if left > 0 else "")
                                          + extra}


# --- Excel

def _cell_value(v):
    if isinstance(v, str):
        s = v.strip()
        if s.startswith("="):
            return s
        try:
            return int(s) if re.fullmatch(r"-?\d+", s) else float(s) if re.fullmatch(r"-?\d*\.\d+", s) else v
        except ValueError:
            return v
    return v


def create_spreadsheet(ws: Workspace, filename: str, sheets: list, style=None) -> dict:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    hd = dict(getattr(style, "header", None) or {})
    if not hd and style is not None and style.accent:
        hd = {"bold": True, "fill": style.accent, "font_color": "#FFFFFF"}
    head_font = Font(bold=hd.get("bold", True), name=hd.get("font") or getattr(style, "body_font", None) or None,
                     color=(hd.get("font_color") or "").lstrip("#") or None)
    head_fill = PatternFill("solid", fgColor=hd["fill"].lstrip("#")) if hd.get("fill") else None
    body_font = Font(name=style.body_font) if style is not None and style.body_font else None
    wb = Workbook()
    wb.remove(wb.active)
    total = 0
    for k, sh in enumerate(sheets or []):
        sh = sh if isinstance(sh, dict) else {"name": f"Sheet{k + 1}", "rows": sh}
        name = re.sub(r"[\[\]:*?/\\]", "_", str(sh.get("name") or f"Sheet{k + 1}"))[:31]
        wsheet = wb.create_sheet(name)
        rows = sh.get("rows") or []
        for r, row in enumerate(rows, start=1):
            row = row if isinstance(row, list) else [row]
            for c, v in enumerate(row, start=1):
                cell = wsheet.cell(row=r, column=c, value=_cell_value(v))
                if r == 1:
                    cell.font = head_font
                    if head_fill is not None:
                        cell.fill = head_fill
                elif body_font is not None:
                    cell.font = body_font
        for spec in sh.get("images") or []:
            from openpyxl.drawing.image import Image as XLImage

            spec = spec if isinstance(spec, dict) else {"image": str(spec)}
            path, _ = _image(ws, spec.get("image", ""))
            pic = XLImage(str(path))
            if pic.width > 480:
                pic.height, pic.width = int(pic.height * 480 / pic.width), 480
            cell = str(spec.get("cell") or "").upper()
            wsheet.add_image(pic, cell if re.fullmatch(r"[A-Z]{1,3}[1-9]\d*", cell) else
                             f"{get_column_letter((max((len(r) for r in rows if isinstance(r, list)), default=1)) + 2)}2")
        formats = sh.get("number_formats") if isinstance(sh.get("number_formats"), dict) else {}
        for col, fmt in formats.items():
            if re.fullmatch(r"[A-Za-z]{1,3}", str(col)) and isinstance(fmt, str):
                for cell in wsheet[str(col).upper()][1:]:
                    cell.number_format = fmt
        widths = {}
        for row in rows:
            for c, v in enumerate(row if isinstance(row, list) else [row], start=1):
                widths[c] = max(widths.get(c, 0), len(str(v)))
        for c, w in widths.items():
            wsheet.column_dimensions[get_column_letter(c)].width = min(max(10, w + 2), 60)
        wsheet.freeze_panes = "A2" if len(rows) > 1 else None
        total += len(rows)
    if not wb.sheetnames:
        wb.create_sheet("Sheet1")
    path = unique_path(ws.outputs, safe_name(filename, ".xlsx"))
    wb.save(path)
    return {"file": path.name, "summary": f"Created {path.name}: {len(wb.sheetnames)} sheet(s), {total} rows."}


# ----------------------------------------------------------------------------- read

def _md_table(rows: list[list]) -> str:
    if not rows:
        return ""
    width = max(len(r) for r in rows)
    rows = [[("" if v is None else str(v)).replace("|", "\\|").replace("\n", " ") for v in r] +
            [""] * (width - len(r)) for r in rows]
    out = ["| " + " | ".join(rows[0]) + " |", "|" + "---|" * width]
    out += ["| " + " | ".join(r) + " |" for r in rows[1:]]
    return "\n".join(out)


def extract_docx(path: Path) -> str:
    from docx import Document

    doc = Document(str(path))
    out = []
    body = doc.element.body
    tables = iter(doc.tables)
    paras = iter(doc.paragraphs)
    for child in body.iterchildren():
        tag = child.tag.split("}")[-1]
        if tag == "p":
            p = next(paras)
            text = p.text.strip()
            if not text:
                continue
            style = (p.style.name or "").lower() if p.style is not None else ""
            m = re.match(r"heading (\d)", style)
            if style == "title":
                out.append(f"# {text}")
            elif m:
                out.append("#" * (int(m.group(1)) + 1) + " " + text)
            elif "list" in style:
                out.append(f"- {text}")
            else:
                out.append(text)
        elif tag == "tbl":
            t = next(tables)
            out.append(_md_table([[c.text for c in row.cells] for row in t.rows]))
    return "\n\n".join(out)


TEMPLATE_SLIDES = 25        # a deck with this many slides and many layouts is treated as a template


def extract_pptx(path: Path, auto_template: bool = True) -> str:
    from pptx import Presentation

    prs = Presentation(str(path))
    if auto_template and len(prs.slides) >= TEMPLATE_SLIDES and len(prs.slide_layouts) >= 10:
        from .templates import codify_pptx, pptx_guide

        return (pptx_guide(Path(path).name, codify_pptx(prs), limit=22) + f"\n(It has {len(prs.slides)} sample slides; they are "
                f"not used. For a plain deck in its look, pass design=\"{Path(path).name}\" to create_presentation.)")
    out = []
    for i, slide in enumerate(prs.slides, start=1):
        title = slide.shapes.title.text.strip() if slide.shapes.title is not None and slide.shapes.title.has_text_frame else ""
        lines = [f"## Slide {i}" + (f": {title}" if title else "")]
        for shape in slide.shapes:
            if shape == slide.shapes.title:
                continue
            if shape.has_text_frame:
                for p in shape.text_frame.paragraphs:
                    t = "".join(r.text for r in p.runs).strip()
                    if t:
                        lines.append("  " * p.level + f"- {t}")
            if getattr(shape, "has_table", False) and shape.has_table:
                lines.append(_md_table([[c.text for c in row.cells] for row in shape.table.rows]))
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame.text.strip():
            lines.append(f"Notes: {slide.notes_slide.notes_text_frame.text.strip()}")
        out.append("\n".join(lines))
    return "\n\n".join(out)


def extract_xlsx(path: Path, max_rows: int = 200) -> str:
    from openpyxl import load_workbook

    wb = load_workbook(str(path), data_only=False, read_only=True)
    out = []
    for wsheet in wb.worksheets:
        rows = []
        for r, row in enumerate(wsheet.iter_rows(values_only=True)):
            if r >= max_rows:
                rows.append([f"... ({wsheet.max_row - max_rows} more rows)"])
                break
            rows.append(list(row))
        while rows and all(v is None for v in rows[-1]):
            rows.pop()
        out.append(f"## Sheet: {wsheet.title}\n\n" + (_md_table(rows) if rows else "(empty)"))
    wb.close()
    return "\n\n".join(out)


LAYOUT_NOTE = ("This file is a layout: a template to fill, not content to summarise. Build the "
               "requested document with the matching fill tool (or design= for a plain deck in its look). When the "
               "user mentions a format, template, layout, brand, theme or look, they mean this file. The layouts "
               "below cover most decks; call describe_template only for a kind of slide that isn't listed.")


def extract(path: Path, mode: str = "auto") -> str:
    """What a file adds to the prompt. ``mode``: "read" (its content, as Markdown), "layout" (its fill
    guide only: the file is a template to fill) or "auto" (the fill guide for files that are clearly
    templates, else the content). Images describe themselves. Long content is truncated to
    MAX_EXTRACT_CHARS."""
    ext = Path(path).suffix.lower()
    if mode == "layout" and ext in (".pptx", ".docx", ".xlsx"):
        from .templates import codify_pptx, guide_for, pptx_guide

        guide = pptx_guide(Path(path).name, codify_pptx(path), limit=22) if ext == ".pptx" else guide_for(Path(path))
        return LAYOUT_NOTE + "\n" + guide
    if ext in IMAGE_EXTENSIONS:
        try:
            from PIL import Image

            with Image.open(path) as im:
                size = f"{im.size[0]}x{im.size[1]}"
        except Exception:
            size = "unknown size"
        return f"[image {Path(path).name}, {size}: place it in a document by this name]"
    fn = {".docx": extract_docx, ".pptx": extract_pptx, ".xlsx": extract_xlsx}.get(ext)
    guide = ""
    if fn is None:
        text = Path(path).read_text(errors="replace")
    elif mode == "read":
        text = extract_pptx(Path(path), auto_template=False) if ext == ".pptx" else fn(Path(path))
    else:
        text = fn(Path(path))
        if ext in (".docx", ".xlsx"):
            from .templates import guide_for, is_fill_template

            if is_fill_template(Path(path)):        # the fill points first; sample text after, if room
                guide = guide_for(Path(path)) + "\n\nCurrent content:\n"
    text = guide + text
    if len(text) > MAX_EXTRACT_CHARS:
        text = text[:MAX_EXTRACT_CHARS] + f"\n\n[... truncated, {len(text) - MAX_EXTRACT_CHARS} more characters]"
    return text


# ----------------------------------------------------------------------------- dispatch

def run_tool(ws: Workspace, name: str, args: dict, styles: dict | None = None) -> dict:
    """Execute one tool call: {"ok", "summary" (for the model), "file" (its name in ws.outputs) or None}.
    ``styles`` maps a kind (word / powerpoint / excel) to a style (template, accent, fonts), if any."""
    style = (styles or {}).get(TOOL_KIND.get(name))
    try:
        if name in ("describe_template", "fill_presentation_template", "fill_document_template",
                    "fill_spreadsheet_template"):
            from . import templates as T

            key = "filename" if name == "describe_template" else "template"
            src = find_design(ws, str(args.get(key, "")), styles)
            if src is None or src.suffix.lower() not in (".pptx", ".docx", ".xlsx"):
                raise ValueError(f"no template named {args.get(key)!r}")
            if name == "describe_template":
                return {"ok": True, "file": None, "summary": T.describe(src, str(args.get("find") or "") or None)}
            if name == "fill_presentation_template":
                if src.suffix.lower() != ".pptx":
                    raise ValueError("fill_presentation_template needs a .pptx template")
                return {"ok": True, **T.fill_pptx(ws, src, args.get("filename", ""), args.get("slides") or [],
                                                   append_to=args.get("append_to"))}
            if name == "fill_document_template":
                if src.suffix.lower() != ".docx":
                    raise ValueError("fill_document_template needs a .docx template")
                return {"ok": True, **T.fill_docx(ws, src, args.get("filename", ""), args.get("fields"), args.get("sections"))}
            if src.suffix.lower() != ".xlsx":
                raise ValueError("fill_spreadsheet_template needs an .xlsx template")
            return {"ok": True, **T.fill_xlsx(ws, src, args.get("filename", ""), args.get("cells"), args.get("tables"))}
        if name == "restyle_presentation":
            design = args.get("design")
            if design and ws.find(str(design)) is None:
                tpl = find_design(ws, str(design), styles)
                if tpl is not None:                  # a style's template, found by name
                    from types import SimpleNamespace

                    design, style = None, SimpleNamespace(template=tpl, accent=None, heading_font=None, body_font=None)
            return {"ok": True, **restyle_presentation(ws, args.get("filename", ""), design,
                                                        args.get("new_filename"), style=style)}
        if name == "read_presentation_text":
            return {"ok": True, **read_presentation_text(ws, args.get("filename", ""))}
        if name == "rewrite_presentation_text":
            return {"ok": True, **rewrite_presentation_text(ws, args.get("filename", ""), args.get("new_filename", ""),
                                                             args.get("segments") or {})}
        if name == "create_word_document":
            r = create_word_document(ws, args.get("filename", "document.docx"), args.get("content", ""),
                                     args.get("title"), style=style)
        elif name == "create_presentation":
            if str(args.get("design") or "").strip().lower() in ("none", "null", "default", "no", "false", "n/a"):
                args = {k: v for k, v in args.items() if k != "design"}        # "no design" said in words
            if args.get("design"):
                from types import SimpleNamespace

                tpl = find_design(ws, str(args["design"]), styles)
                if tpl is None or tpl.suffix.lower() != ".pptx":
                    raise ValueError(f"no deck named {args['design']!r} to use as the design")
                style = SimpleNamespace(template=tpl, accent=None, heading_font=None, body_font=None)
            r = create_presentation(ws, args.get("filename", "presentation.pptx"), args.get("title", ""),
                                    args.get("slides") or [], args.get("subtitle"), style=style,
                                    append_to=args.get("append_to"))
        elif name == "create_spreadsheet":
            r = create_spreadsheet(ws, args.get("filename", "workbook.xlsx"), args.get("sheets") or [], style=style)
        elif name == "read_document":
            p = ws.find(args.get("filename", ""))
            if p is None:
                return {"ok": False, "summary": f"No file named {args.get('filename')!r}.", "file": None}
            return {"ok": True, "summary": extract(p), "file": None}
        else:
            return {"ok": False, "summary": f"Unknown tool {name!r}.", "file": None}
        return {"ok": True, **r}
    except Exception as e:  # a bad tool call is reported back to the model, not raised
        return {"ok": False, "summary": f"{name} failed: {type(e).__name__}: {e}", "file": None}
