"""Codified templates: find the points to fill in a .pptx / .docx / .xlsx once, then fill them by code.

The model never sees a template's design or sample content, only a short *fill guide*: the slots
it can fill and how much each holds. It answers with text and image names; this module puts them
into the template, then checks and repairs the result:

* **PowerPoint**: each layout's placeholders become slots (`title`, `subtitle`, `body1`,
  `heading1`, `image`, `table`), with a capacity estimated from the box size.
  * Text over capacity is shrunk (autofit scale); far over, the extra bullets continue on a
    "(cont.)" slide.
  * Empty boxes are removed. Unknown layouts or slots are reported.
* **Word**: `{{name}}` placeholders (body, tables, headers, footers), content controls (by tag or
  title), and sections under headings. Placeholders keep their run formatting. A section's sample
  text is replaced by the new Markdown. Placeholders left unfilled are reported.
* **Excel**: labelled input cells (a text label with an empty cell to its right), Excel tables
  (header row and columns), named ranges and `{{name}}` cells.
  * Table rows copy the first data row's styles and extend the table's range.
  * Formulas are kept.

Every filled file is saved and opened again before it is reported as created.
"""

from __future__ import annotations

import copy
import re
from pathlib import Path

EMU = 914400
TEXT_ROLES = ("title", "subtitle", "heading", "body")


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-") or "layout"


# ----------------------------------------------------------------------------- PowerPoint

def _capacity(w_in: float, h_in: float, role: str) -> dict:
    pt = {"title": 32 if h_in >= 1.0 else 24, "subtitle": 20, "heading": 16, "body": 18}[role]
    cpl = max(8, int(w_in * 72 / (0.52 * pt)))                   # characters per line
    lines = max(1, int(h_in * 72 / (1.3 * pt)))
    cap = {"max_chars": int(cpl * lines * 0.9)}
    if role == "body":
        cap["max_items"] = max(1, min(10, lines))
        cap["item_chars"] = cpl * 2
    return cap


def codify_pptx(prs_or_path) -> dict:
    """Layouts and their fillable slots."""
    from pptx import Presentation
    from pptx.enum.shapes import PP_PLACEHOLDER as P

    prs = prs_or_path if hasattr(prs_or_path, "slide_layouts") else Presentation(str(prs_or_path))
    roles = {P.TITLE: "title", P.CENTER_TITLE: "title", P.SUBTITLE: "subtitle", P.BODY: "body", P.OBJECT: "body",
             P.PICTURE: "image", P.TABLE: "table", P.VERTICAL_BODY: "body", P.VERTICAL_OBJECT: "body"}
    layouts, seen = [], {}
    for index, lay in enumerate(prs.slide_layouts):
        raw = []
        for ph in lay.placeholders:
            role = roles.get(ph.placeholder_format.type)
            if role is None or ph.width is None or ph.height is None:
                continue
            w, h = ph.width / EMU, ph.height / EMU
            if role == "body" and h < 0.8:
                role = "heading"                                    # short text boxes above columns
            raw.append({"role": role, "idx": ph.placeholder_format.idx, "box": [round(ph.left / EMU, 2),
                        round(ph.top / EMU, 2), round(w, 2), round(h, 2)]})
        raw.sort(key=lambda s: (round(s["box"][1] * 2) / 2, s["box"][0]))   # reading order
        counts, slots = {}, []
        for s in raw:
            counts[s["role"]] = counts.get(s["role"], 0) + 1
        seq = {}
        for s in raw:
            seq[s["role"]] = seq.get(s["role"], 0) + 1
            name = s["role"] if counts[s["role"]] == 1 else f"{s['role']}{seq[s['role']]}"
            if s["role"] in TEXT_ROLES:
                s.update(_capacity(s["box"][2], s["box"][3], s["role"]))
            slots.append({"name": name, **s})
        lid = slug(lay.name)
        if lid in seen:
            seen[lid] += 1
            lid = f"{lid}-{seen[lid]}"
        else:
            seen[lid] = 1
        layouts.append({"id": lid, "name": lay.name, "index": index, "slots": slots})
    return {"kind": "pptx", "size": [round(prs.slide_width / EMU, 2), round(prs.slide_height / EMU, 2)],
            "layouts": layouts, "sample_slides": len(prs.slides)}


def _slot_text(s: dict) -> str:
    if s["role"] == "body":
        return f"{s['name']}≤{s['max_items']}×{s['item_chars']}"
    if s["role"] in TEXT_ROLES:
        return f"{s['name']}≤{s['max_chars']}"
    return s["name"]


def pptx_guide(name: str, spec: dict, limit: int | None = None, find: str | None = None, brief: bool = False,
               header: bool = True) -> str:
    """The layout menu the model fills from: one line per family of layouts (colour variants with the
    same slots are listed on it). ``limit`` keeps the first families (the template's own order);
    ``find`` keeps families whose id or slots contain one of its words; ``brief`` lists slot names
    without capacities (a cheap overview of a big template)."""
    families: dict[str, list] = {}
    for lay in spec["layouts"]:
        if not lay["slots"]:
            continue
        sig = tuple(_slot_text(s) for s in lay["slots"])
        key = slug(re.split(r",| - ", lay["name"])[0]) + "|" + "|".join(sig)
        families.setdefault(key, [sig, []])[1].append(lay["id"])
    rows = list(families.values())
    if find:
        words = [w for w in re.split(r"[\s,;/]+", find.lower()) if w]
        rows = [r for r in rows if any(w in (" ".join(r[1]) + " " + " ".join(r[0])).lower() for w in words)]
    lines = [] if not header else [f"Template {name} ({spec['size'][0]:g} x {spec['size'][1]:g} in, {len(spec['layouts'])} layouts). Fill it with "
             f"fill_presentation_template(template=\"{name}\", slides=[{{\"layout\": id, slot: text, ...}}]): body slots take "
             "a list of bullets (two-space indent = sub-point), image slots an image name. slot≤N: about N characters "
             "fit; body≤B×C: about B bullets of C characters. Code shrinks or continues overflow and removes empty boxes.",
             "Layouts (id: slots | variants):"]
    if not header:
        lines.append(f"Layouts in {name}" + (f" matching {find!r}" if find else "") + (
            " (slot names; ask with find=<word> for capacities):" if brief else " (id: slots | variants):"))
    if find and not limit and len(rows) > FIND_MAX:
        lines.append(f"({len(rows)} match; the first {FIND_MAX} are below: use a narrower word for others.)")
        rows = rows[:FIND_MAX]
    for sig, ids in rows[:limit] if limit else rows:
        if brief:
            more = f" (+{len(ids) - 1} variant{'s' if len(ids) > 2 else ''})" if len(ids) > 1 else ""
            lines.append(f"- {ids[0]}: {_slot_counts(sig)}{more}")
            continue
        variants = f" | {', '.join(i.removeprefix(_common(ids)) or i for i in ids[1:6])}" if len(ids) > 1 else ""
        lines.append(f"- {ids[0]}: {', '.join(sig)}{variants}")
    if limit and len(rows) > limit:
        lines.append(f"({len(rows) - limit} more layout families exist, mostly variants and special slides; the ones above "
                     f"cover most decks. describe_template(\"{name}\", find=<word>) finds others.)")
    if find and not rows:
        lines.append("(none match: describe_template without find lists every family by name.)")
    return "\n".join(lines)


FIND_MAX = 12          # describe_template(find=...) lists at most this many families in full


def _slot_counts(sig) -> str:
    """Slot names with numbered runs counted: "title, heading×21, image×30" (a cheap overview)."""
    order, counts = [], {}
    for x in sig:
        name = x.split("≤")[0]
        base = re.sub(r"\d+$", "", name)
        if base not in counts:
            order.append(base)
            counts[base] = 0
        counts[base] += 1
    return ", ".join(b if counts[b] == 1 else f"{b}×{counts[b]}" for b in order)


def describe(path: Path, find: str | None = None) -> str:
    """describe_template's answer. A deck: every layout family by slot names (cheap), or with ``find``
    the matching families with capacities. Word and Excel templates: their full fill guide."""
    if Path(path).suffix.lower() == ".pptx":
        spec = codify_pptx(path)
        return pptx_guide(Path(path).name, spec, find=find or None, brief=not find, header=False)
    return guide_for(Path(path))


def _common(ids: list[str]) -> str:
    """The shared id prefix up to a dash, so variants print as their distinct part."""
    first, cut = ids[0], 0
    for i in range(1, len(first) + 1):
        if all(x.startswith(first[:i]) for x in ids):
            cut = i
    return first[:first.rfind("-", 0, cut) + 1] if "-" in first[:cut] else ""


def _set_autofit(text_frame, scale: float) -> None:
    from pptx.oxml.ns import qn

    body = text_frame._txBody.bodyPr
    for tag in ("a:noAutofit", "a:spAutoFit", "a:normAutofit"):
        for el in body.findall(qn(tag)):
            body.remove(el)
    el = body.makeelement(qn("a:normAutofit"), {"fontScale": str(int(scale * 100000)),
                                                "lnSpcReduction": "10000" if scale < 0.9 else "0"})
    body.append(el)


def _lines(v) -> list[str]:
    if isinstance(v, list):
        return [str(x) for x in v if str(x).strip()]
    return [x for x in str(v).split("\n") if x.strip()]


def _split_overflow(items: list[dict], by_id: dict) -> tuple[list[dict], list[str]]:
    """Bullets far beyond a body slot's capacity continue on a copy of the slide."""
    out, fixes = [], []
    for n, item in enumerate(items, 1):
        lay = by_id.get(str(item.get("layout", "")))
        queue = [item]
        while queue:
            cur = queue.pop(0)
            extra = None
            for s in (lay or {}).get("slots", []):
                if s["role"] != "body" or s["name"] not in cur:
                    continue
                vals = _lines(cur[s["name"]])
                limit = max(s["max_items"], 1)
                if len(vals) > int(limit * 1.3) + 1:
                    cur = dict(cur, **{s["name"]: vals[:limit]})
                    extra = dict(cur, **{s["name"]: vals[limit:]})
                    for t in (x for x in lay["slots"] if x["role"] == "title"):
                        extra[t["name"]] = f"{str(cur.get(t['name'], '')).removesuffix(' (cont.)')} (cont.)"
                    fixes.append(f"slide {n}: {len(vals)} bullets in {s['name']} continued on a new slide")
                    break
            out.append(cur)
            if extra:
                queue.append(extra)
    return out, fixes


def _pick_layout(lid: str, spec: dict) -> dict | None:
    by_id = {l["id"]: l for l in spec["layouts"]}
    if lid in by_id:
        return by_id[lid]
    s = slug(lid)
    for l in spec["layouts"]:                     # a prefix ("section-divider") or a near-miss
        if l["id"].startswith(s) or s.startswith(l["id"]):
            return l
    return None


def fill_pptx(ws, template: Path, filename: str, slides: list, append_to: str | None = None) -> dict:
    """Fill the template's layouts slide by slide into a new deck, or with ``append_to`` onto the end of a
    deck filled from it earlier (a long deck is built a few slides per call)."""
    from pptx import Presentation

    from .documents import _add_table, _bodies, _clear_slides, _fit, _image, _own_deck, safe_name, unique_path

    earlier = _own_deck(ws, append_to) if append_to else None
    prs = Presentation(str(earlier or template))
    spec = codify_pptx(prs)                 # a deck filled from the template keeps all of its layouts
    if earlier is None:
        _clear_slides(prs)
    elif [l["name"] for l in spec["layouts"]] != [l["name"] for l in codify_pptx(template)["layouts"]]:
        raise ValueError(f"append_to: {earlier.name} was not filled from {template.name}")
    fixes, warnings = [], []
    items = []
    for n, item in enumerate(slides or [], 1):
        item = item if isinstance(item, dict) else {"title": str(item)}
        lay = _pick_layout(str(item.get("layout", "")), spec)
        if lay is None:
            from .documents import _find_layout

            fallback = _find_layout(prs, "content")
            lay = next(l for l in spec["layouts"] if l["index"] == list(prs.slide_layouts).index(fallback))
            warnings.append(f"slide {n}: no layout {item.get('layout')!r}; used {lay['id']}")
        item = dict(item, layout=lay["id"])
        # common aliases the model may use for the main text slots
        names = {s["name"] for s in lay["slots"]}
        for alias, target in (("bullets", "body"), ("text", "body"), ("body", "body1"), ("bullets", "body1"),
                              ("image_name", "image"), ("picture", "image")):
            if alias in item and target in names and target not in item and alias not in names:
                item[target] = item.pop(alias)
        items.append(item)
    by_id = {l["id"]: l for l in spec["layouts"]}
    items, split_fixes = _split_overflow(items, by_id)
    fixes += split_fixes
    removed = 0
    for n, item in enumerate(items, 1):
        lay = by_id[item["layout"]]
        slide = prs.slides.add_slide(prs.slide_layouts[lay["index"]])
        phs = {ph.placeholder_format.idx: ph for ph in slide.placeholders}
        known = {s["name"] for s in lay["slots"]} | {"layout", "notes"}
        for key in set(item) - known:
            warnings.append(f"slide {n}: {lay['id']} has no slot {key!r} (it has {', '.join(s['name'] for s in lay['slots'])})")
        for s in lay["slots"]:
            ph = phs.get(s["idx"])
            if ph is None:
                continue
            val = item.get(s["name"])
            if val in (None, "", []):
                ph._element.getparent().remove(ph._element)
                removed += 1
                continue
            if s["role"] in TEXT_ROLES:
                lines = _lines(val) if s["role"] == "body" else [str(val).strip()]
                tf = ph.text_frame
                for k, line in enumerate(lines):
                    level = min((len(line) - len(line.lstrip(" "))) // 2, 4) if s["role"] == "body" else 0
                    p = tf.paragraphs[0] if k == 0 else tf.add_paragraph()
                    p.text, p.level = re.sub(r"^\s*[-*•]\s*", "", line).strip(), level
                chars = sum(len(x.strip()) for x in lines)
                over = chars / max(1, s["max_chars"])
                if s["role"] == "body":
                    over = max(over, len(lines) / max(1, s["max_items"]))
                if over > 1.0:
                    scale = max(0.55, min(1.0, 1 / over))
                    _set_autofit(tf, scale)
                    fixes.append(f"slide {n}: {s['name']} shrunk to {int(scale * 100)}% to fit")
            elif s["role"] == "image":
                try:
                    path, _ = _image(ws, str(val))
                except ValueError as e:
                    warnings.append(f"slide {n}: {e}")
                    ph._element.getparent().remove(ph._element)
                    continue
                if hasattr(ph, "insert_picture"):
                    ph.insert_picture(str(path))                     # cropped to the placeholder's shape
                else:
                    from PIL import Image

                    with Image.open(path) as im:
                        iw, ih = im.size
                    x, y, w, h = _fit(iw, ih, ph.left, ph.top, ph.width, ph.height)
                    slide.shapes.add_picture(str(path), x, y, w, h)
                    ph._element.getparent().remove(ph._element)
            elif s["role"] == "table":
                rows = val if isinstance(val, list) else []
                if rows:
                    from pptx.util import Pt

                    left, top, width, height = ph.left, ph.top, ph.width, ph.height
                    ph._element.getparent().remove(ph._element)
                    ncols = max(len(r) if isinstance(r, list) else 1 for r in rows)
                    tbl = slide.shapes.add_table(len(rows), ncols, left, top, width, min(height, Pt(30) * len(rows))).table
                    for r, row in enumerate(rows):
                        row = row if isinstance(row, list) else [row]
                        for c in range(ncols):
                            tbl.cell(r, c).text = "" if c >= len(row) else str(row[c])
        for ph in _bodies(slide):                                   # anything left empty would show "Click to add"
            if ph.has_text_frame and not ph.text_frame.text.strip():
                ph._element.getparent().remove(ph._element)
                removed += 1
        if item.get("notes"):
            slide.notes_slide.notes_text_frame.text = str(item["notes"])
    if removed:
        fixes.append(f"removed {removed} empty placeholder(s)")
    path = earlier or unique_path(ws.outputs, safe_name(filename or f"{template.stem} filled", ".pptx"))
    prs.save(path)
    from .documents import deck_outline

    again = Presentation(str(path))                                 # it must open again
    head = (f"Added {len(items)} slide(s) to {path.name} with {template.name}'s layouts" if earlier else
            f"Filled {len(items)} slide(s) on {template.name} into {path.name}")
    out = _report(head, fixes, warnings)
    return {"file": path.name, "summary": out + (" " + deck_outline(again) if earlier else "")}


def _report(head: str, fixes: list[str], warnings: list[str]) -> str:
    out = head + "."
    if fixes:
        out += " Fixed: " + "; ".join(fixes[:12]) + "."
    if warnings:
        out += " Check: " + "; ".join(warnings[:12]) + "."
    return out


# ----------------------------------------------------------------------------- Word

FIELD_RE = re.compile(r"\{\{\s*([\w .\-]+?)\s*\}\}")


def _doc_paragraphs(doc):
    """Body, table-cell, header and footer paragraphs (where placeholders can live)."""
    yield from ((p, "body") for p in doc.paragraphs)
    for t in doc.tables:
        for row in t.rows:
            for cell in row.cells:
                yield from ((p, "table") for p in cell.paragraphs)
    for sec in doc.sections:
        for part, where in ((sec.header, "header"), (sec.footer, "footer")):
            if part is not None:
                yield from ((p, where) for p in part.paragraphs)


def _controls(doc):
    from docx.oxml.ns import qn

    for sdt in doc.element.body.iter(qn("w:sdt")):
        pr = sdt.find(qn("w:sdtPr"))
        if pr is None:
            continue
        tag = pr.find(qn("w:tag"))
        alias = pr.find(qn("w:alias"))
        name = (tag.get(qn("w:val")) if tag is not None else None) or (alias.get(qn("w:val")) if alias is not None else None)
        if name:
            yield name, sdt


def codify_docx(path) -> dict:
    from docx import Document

    doc = Document(str(path))
    fields = {}
    for p, where in _doc_paragraphs(doc):
        for m in FIELD_RE.finditer(p.text):
            fields.setdefault(m.group(1), {"name": m.group(1), "where": where, "context": p.text.strip()[:80]})
    controls = [name for name, _ in _controls(doc)]
    sections = []
    for p in doc.paragraphs:
        style = (p.style.name if p.style is not None else "") or ""
        m = re.match(r"Heading (\d)", style)
        if m and p.text.strip():
            sections.append({"heading": p.text.strip(), "level": int(m.group(1))})
    return {"kind": "docx", "fields": list(fields.values()), "controls": controls, "sections": sections}


def docx_guide(name: str, spec: dict) -> str:
    lines = [f"Template {name}. Fill it with fill_document_template(template=\"{name}\", fields={{name: text}}, "
             "sections={heading: markdown}). Code keeps the template's formatting and reports anything left unfilled."]
    if spec["fields"]:
        lines.append("Fields: " + "; ".join(f"{f['name']} ({f['where']}: \"{f['context'][:50]}\")" for f in spec["fields"][:40]))
    if spec["controls"]:
        lines.append("Content controls (fill as fields): " + ", ".join(spec["controls"][:40]))
    if spec["sections"]:
        lines.append("Sections (write Markdown under a heading; it replaces the template's sample text there): "
                     + "; ".join(("  " * (s["level"] - 1)) + s["heading"] for s in spec["sections"][:40]))
    return "\n".join(lines)


def _replace_in_paragraph(p, values: dict, used: set) -> None:
    """Fill {{name}} keeping formatting: in place when a placeholder sits in one run, else the
    paragraph's runs are merged into the first one."""
    for run in p.runs:
        def sub(m):
            if m.group(1) in values:
                used.add(m.group(1))
                return str(values[m.group(1)])
            return m.group(0)
        if "{{" in run.text:
            run.text = FIELD_RE.sub(sub, run.text)
    if "{{" in p.text and FIELD_RE.search(p.text) and any(k in p.text for k in values):
        text = FIELD_RE.sub(lambda m: (used.add(m.group(1)) or str(values[m.group(1)])) if m.group(1) in values
                            else m.group(0), p.text)
        runs = p.runs
        if runs:
            runs[0].text = text
            for r in runs[1:]:
                r._r.getparent().remove(r._r)


def fill_docx(ws, template: Path, filename: str, fields: dict | None, sections: dict | None) -> dict:
    from docx import Document
    from docx.oxml.ns import qn

    from .documents import _md_into, safe_name, unique_path

    doc = Document(str(template))
    fields = {str(k).strip("{} "): v for k, v in (fields or {}).items()}
    used, fixes, warnings = set(), [], []
    for p, _ in list(_doc_paragraphs(doc)):
        if "{{" in p.text:
            _replace_in_paragraph(p, fields, used)
    for name, sdt in _controls(doc):
        if name in fields:
            texts = list(sdt.iter(qn("w:t")))
            if texts:
                texts[0].text = str(fields[name])
                for t in texts[1:]:
                    t.text = ""
            used.add(name)
    # sections: replace what sits under a heading (until the next heading of the same or higher level)
    paras = doc.paragraphs
    for heading, md in (sections or {}).items():
        idx = next((i for i, p in enumerate(paras) if p.text.strip().lower() == str(heading).strip().lower()
                    and re.match(r"Heading (\d)", (p.style.name if p.style is not None else "") or "")), None)
        if idx is None:
            warnings.append(f"no section headed {heading!r}")
            continue
        level = int(re.match(r"Heading (\d)", paras[idx].style.name).group(1))
        anchor = paras[idx]._p
        nxt = anchor.getnext()
        dropped = 0
        while nxt is not None and nxt.tag != qn("w:sectPr"):
            if nxt.tag == qn("w:p"):
                style = nxt.find(qn("w:pPr"))
                sname = ""
                if style is not None and style.find(qn("w:pStyle")) is not None:
                    sname = style.find(qn("w:pStyle")).get(qn("w:val")) or ""
                m = re.match(r"Heading(\d)", sname.replace(" ", ""))
                if m and int(m.group(1)) <= level:
                    break
            following = nxt.getnext()
            nxt.getparent().remove(nxt)
            dropped += 1
            nxt = following
        before = len(doc.element.body)
        _md_into(doc, ws, str(md))
        new = list(doc.element.body)[before - 1:-1] if doc.element.body[-1].tag == qn("w:sectPr") else list(doc.element.body)[before:]
        for el in reversed(new):
            anchor.addnext(el)
        if dropped:
            fixes.append(f"replaced the sample text under {heading!r}")
    unknown = [k for k in fields if k not in used]
    if unknown:
        warnings.append("unknown fields: " + ", ".join(unknown[:10]))
    left = sorted({m.group(1) for p, _ in _doc_paragraphs(doc) for m in FIELD_RE.finditer(p.text)})
    if left:
        warnings.append("still unfilled: " + ", ".join(left[:15]))
    path = unique_path(ws.outputs, safe_name(filename or f"{template.stem} filled", ".docx"))
    doc.save(path)
    Document(str(path))
    return {"file": path.name, "summary": _report(f"Filled {template.name} into {path.name} "
                                                  f"({len(used)} field(s), {len(sections or {})} section(s))",
                                                  fixes, warnings)}


# ----------------------------------------------------------------------------- Excel

def codify_xlsx(path) -> dict:
    from openpyxl import load_workbook

    wb = load_workbook(str(path))
    sheets = []
    for ws in wb.worksheets:
        labels, fields = [], []
        for row in ws.iter_rows(min_row=1, max_row=min(ws.max_row, 200)):
            for c in row:
                if isinstance(c.value, str):
                    for m in FIELD_RE.finditer(c.value):
                        fields.append({"name": m.group(1), "cell": f"{ws.title}!{c.coordinate}"})
                    label = c.value.strip()
                    right = ws.cell(row=c.row, column=c.column + 1)
                    if (label and len(label) <= 60 and not label.startswith("=") and right.value in (None, "")
                            and not FIELD_RE.search(label) and len(labels) < 40):
                        labels.append({"label": label.rstrip(":"), "cell": f"{ws.title}!{right.coordinate}"})
        tables = []
        for name, t in ws.tables.items():
            ref = t.ref if hasattr(t, "ref") else t
            from openpyxl.utils import range_boundaries

            c1, r1, c2, r2 = range_boundaries(ref)
            headers = [ws.cell(row=r1, column=c).value for c in range(c1, c2 + 1)]
            tables.append({"name": name, "ref": ref, "columns": [str(h) for h in headers], "rows": r2 - r1})
        sheets.append({"sheet": ws.title, "labels": labels, "fields": fields, "tables": tables})
    names = []
    try:
        for name, dn in wb.defined_names.items():
            names.append({"name": name, "ref": dn.attr_text})
    except AttributeError:
        pass
    return {"kind": "xlsx", "sheets": sheets, "names": names[:40]}


def xlsx_guide(name: str, spec: dict) -> str:
    lines = [f"Template {name}. Fill it with fill_spreadsheet_template(template=\"{name}\", cells={{label or "
             "\"Sheet!B3\" or field or named range: value}, tables={table name: [[row values in column order]]}). "
             "Code keeps formulas and styles, extends tables, and reports unknown targets."]
    for sh in spec["sheets"]:
        bits = []
        if sh["labels"]:
            bits.append("inputs: " + "; ".join(f"{l['label']} → {l['cell']}" for l in sh["labels"][:25]))
        if sh["fields"]:
            bits.append("fields: " + ", ".join(f"{f['name']} ({f['cell']})" for f in sh["fields"][:25]))
        if sh["tables"]:
            bits.append("tables: " + "; ".join(f"{t['name']} ({', '.join(t['columns'])})" for t in sh["tables"]))
        if bits:
            lines.append(f"- {sh['sheet']}: " + " | ".join(bits))
    if spec["names"]:
        lines.append("Named ranges: " + ", ".join(n["name"] for n in spec["names"]))
    return "\n".join(lines)


def fill_xlsx(ws_, template: Path, filename: str, cells: dict | None, tables: dict | None) -> dict:
    from openpyxl import load_workbook
    from openpyxl.utils import get_column_letter, range_boundaries

    from .documents import _cell_value, safe_name, unique_path

    wb = load_workbook(str(template))
    spec = codify_xlsx(template)
    labels = {l["label"].lower(): l["cell"] for sh in spec["sheets"] for l in sh["labels"]}
    fields = {}
    for sh in spec["sheets"]:
        for f in sh["fields"]:
            fields.setdefault(f["name"], []).append(f["cell"])
    names = {n["name"]: n["ref"] for n in spec["names"]}
    fixes, warnings, done = [], [], 0

    def put(target: str, value) -> None:
        sheet, _, coord = target.replace("$", "").partition("!")
        sheet = sheet.strip("'")
        if sheet not in wb.sheetnames:
            raise KeyError(target)
        wb[sheet][coord] = _cell_value(value)

    for key, value in (cells or {}).items():
        k = str(key).strip()
        try:
            if k.strip("{} ") in fields:                             # {{name}} cells: replace inside the text
                for cell in fields[k.strip("{} ")]:
                    sheet, _, coord = cell.partition("!")
                    c = wb[sheet][coord]
                    whole = FIELD_RE.fullmatch(str(c.value).strip())
                    c.value = _cell_value(value) if whole else FIELD_RE.sub(
                        lambda m: str(value) if m.group(1) == k.strip("{} ") else m.group(0), str(c.value))
            elif "!" in k:
                put(k, value)
            elif k.lower().rstrip(":") in labels:
                put(labels[k.lower().rstrip(":")], value)
            elif k in names:
                put(names[k].split(":")[0], value)
            elif re.fullmatch(r"[A-Za-z]{1,3}\d+", k):
                put(f"{wb.worksheets[0].title}!{k.upper()}", value)
            else:
                warnings.append(f"no input called {k!r}")
                continue
            done += 1
        except KeyError:
            warnings.append(f"no sheet for {k!r}")
    for tname, rows in (tables or {}).items():
        sheet = next((w for w in wb.worksheets if tname in w.tables), None)
        if sheet is None:
            warnings.append(f"no table {tname!r}")
            continue
        t = sheet.tables[tname]
        c1, r1, c2, r2 = range_boundaries(t.ref)
        ncols = c2 - c1 + 1
        style_row = r1 + 1 if r2 > r1 else None
        styles = [copy.copy(sheet.cell(row=style_row, column=c)._style) if style_row else None for c in range(c1, c2 + 1)]
        rows = [r if isinstance(r, list) else [r] for r in rows or []]
        for i, row in enumerate(rows):
            if len(row) != ncols:
                warnings.append(f"{tname} row {i + 1} has {len(row)} values for {ncols} columns")
            for j in range(ncols):
                cell = sheet.cell(row=r1 + 1 + i, column=c1 + j)
                if j < len(row):
                    cell.value = _cell_value(row[j])
                if styles[j] is not None:
                    cell._style = copy.copy(styles[j])
        last = r1 + max(len(rows), 1)
        for rr in range(last + 1, r2 + 1):                          # sample rows beyond the new data are cleared
            for j in range(ncols):
                sheet.cell(row=rr, column=c1 + j).value = None
        t.ref = f"{get_column_letter(c1)}{r1}:{get_column_letter(c2)}{last}"
        fixes.append(f"{tname}: {len(rows)} row(s), range now {t.ref}")
    path = unique_path(ws_.outputs, safe_name(filename or f"{template.stem} filled", ".xlsx"))
    wb.save(path)
    load_workbook(str(path))
    return {"file": path.name, "summary": _report(f"Filled {template.name} into {path.name} ({done} input(s))",
                                                  fixes, warnings)}


# ----------------------------------------------------------------------------- entry points

def guide_for(path: Path) -> str:
    ext = Path(path).suffix.lower()
    if ext == ".pptx":
        return pptx_guide(Path(path).name, codify_pptx(path))
    if ext == ".docx":
        return docx_guide(Path(path).name, codify_docx(path))
    if ext == ".xlsx":
        return xlsx_guide(Path(path).name, codify_xlsx(path))
    raise ValueError("templates are .pptx, .docx or .xlsx files")


def is_fill_template(path: Path) -> bool:
    """Files that are clearly templates: their fill guide replaces their sample text in the prompt."""
    ext = Path(path).suffix.lower()
    try:
        if ext == ".pptx":
            from pptx import Presentation

            prs = Presentation(str(path))
            return len(prs.slides) >= 25 and len(prs.slide_layouts) >= 10
        if ext == ".docx":
            spec = codify_docx(path)
            return bool(spec["fields"] or spec["controls"])
        if ext == ".xlsx":
            spec = codify_xlsx(path)
            return any(sh["fields"] or sh["tables"] for sh in spec["sheets"])
    except Exception:
        return False
    return False
