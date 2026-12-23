"""The office add-on: creating, filling, restyling and reading documents, and how the agent
offers and gates the tools."""

from __future__ import annotations

from pathlib import Path

import pytest

pptx = pytest.importorskip("pptx")
pytest.importorskip("docx")
pytest.importorskip("openpyxl")

from localcua.office import documents as S  # noqa: E402
from localcua.office import templates as T  # noqa: E402

from conftest import RecordingChannel, call  # noqa: E402


def _png(path: Path, size=(800, 600)):
    from PIL import Image

    Image.new("RGB", size, "teal").save(path)


# -- create and read ---------------------------------------------------------------------

def test_word_round_trip(tmp_path):
    ws = S.Workspace(tmp_path)
    r = S.run_tool(ws, "create_word_document", {
        "filename": "../../etc/report", "title": "Quarterly report",
        "content": "# Quarterly Report\n\n# Summary\nRevenue **grew** 12%.\n\n## Items\n- first\n  - nested\n1. step\n\n"
                   "| Region | Sales |\n|---|---|\n| North | 10 |\n| **Total** | **10** |\n\n```\ncode block\n```"})
    assert r["ok"] and r["file"] == "report.docx" and (ws.outputs / "report.docx").is_file()
    text = S.extract(ws.outputs / "report.docx")
    for want in ("# Quarterly report", "## Summary", "Revenue grew 12%.", "- first", "| Region | Sales |",
                 "| North | 10 |", "| Total | 10 |", "code block"):
        assert want in text, want
    assert "Quarterly Report" not in text and "**" not in text
    again = S.run_tool(ws, "create_word_document", {"filename": "report.docx", "content": "x"})
    assert again["file"] == "report (2).docx"


def test_powerpoint_round_trip(tmp_path):
    ws = S.Workspace(tmp_path)
    r = S.run_tool(ws, "create_presentation", {
        "filename": "deck", "title": "Speculative decoding", "subtitle": "How it works",
        "slides": [{"title": "Idea", "bullets": ["Draft cheaply", "  verify in one pass"], "notes": "say why"},
                   {"title": "Results", "bullets": "1.5x faster\nlossless"}]})
    assert r["ok"] and r["file"] == "deck.pptx" and "3 slides" in r["summary"]
    text = S.extract(ws.outputs / "deck.pptx")
    for want in ("## Slide 1: Speculative decoding", "## Slide 2: Idea", "- Draft cheaply", "  - verify in one pass",
                 "Notes: say why", "## Slide 3: Results", "- lossless"):
        assert want in text, want
    prs = pptx.Presentation(str(ws.outputs / "deck.pptx"))
    assert abs(prs.slide_width / prs.slide_height - 16 / 9) < 0.01  # widescreen


def test_excel_round_trip(tmp_path):
    from openpyxl import load_workbook

    ws = S.Workspace(tmp_path)
    r = S.run_tool(ws, "create_spreadsheet", {"filename": "budget.xlsx", "sheets": [
        {"name": "Q1/costs", "rows": [["Item", "Cost"], ["Rent", "1200"], ["Food", 300.5], ["Total", "=SUM(B2:B3)"]]}]})
    assert r["ok"] and "4 rows" in r["summary"]
    sh = load_workbook(ws.outputs / "budget.xlsx")["Q1_costs"]
    assert sh["B2"].value == 1200 and sh["B3"].value == 300.5 and sh["B4"].value == "=SUM(B2:B3)"
    assert sh["A1"].font.bold
    text = S.extract(ws.outputs / "budget.xlsx")
    assert "## Sheet: Q1_costs" in text and "| Total | =SUM(B2:B3) |" in text


def test_bad_tool_arguments_are_reported_not_raised(tmp_path):
    ws = S.Workspace(tmp_path)
    r = S.run_tool(ws, "create_spreadsheet", {"filename": "x", "sheets": [{"name": "a", "rows": [[{"nested": 1}]]}]})
    assert r["ok"] is False and "failed" in r["summary"]
    assert S.run_tool(ws, "read_document", {"filename": "missing.docx"})["ok"] is False


# -- decks: tables, restyle, rewrite --------------------------------------------------------

SLIDES = [
    {"title": "Plan", "bullets": ["First", "  detail"], "notes": "say it slowly"},
    {"title": "Costs", "layout": "table", "table": [["Item", "Cost"], ["Rent", "1200"], ["Food", "300"]]},
    {"title": "Then and now", "layout": "two_column", "left": ["before"], "right": ["after"]},
    {"title": "Part two", "layout": "section", "bullets": ["the rollout"]},
]


def _themed_template(path: Path, font: str = "Georgia"):
    """A 16:9 design deck whose theme fonts are ``font``."""
    from lxml import etree

    prs = pptx.Presentation()
    S._widescreen(prs)
    for rel in prs.slide_master.part.rels.values():
        if rel.reltype.endswith("/theme"):
            root = etree.fromstring(rel.target_part.blob)
            ns = {"a": "http://schemas.openxmlformats.org/drawingml/2006/main"}
            for which in ("majorFont", "minorFont"):
                root.find(f".//a:fontScheme/a:{which}/a:latin", ns).set("typeface", font)
            rel.target_part._blob = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
    s = prs.slides.add_slide(prs.slide_layouts[0])
    s.shapes.title.text = "Old approved content"
    prs.save(path)


def _theme_font(prs) -> str:
    from lxml import etree

    for rel in prs.slide_masters[0].part.rels.values():
        if rel.reltype.endswith("/theme"):
            root = etree.fromstring(rel.target_part.blob)
            ns = {"a": "http://schemas.openxmlformats.org/drawingml/2006/main"}
            return root.find(".//a:fontScheme/a:majorFont/a:latin", ns).get("typeface")
    return ""


def test_table_slides(tmp_path):
    ws = S.Workspace(tmp_path)
    r = S.run_tool(ws, "create_presentation", {"filename": "t", "title": "Deck", "slides": SLIDES})
    assert r["ok"], r
    prs = pptx.Presentation(str(ws.outputs / r["file"]))
    slide = prs.slides[2]
    tables = [sh for sh in slide.shapes if getattr(sh, "has_table", False) and sh.has_table]
    assert len(tables) == 1 and tables[0].table.cell(1, 1).text == "1200"
    assert not [ph for ph in S._bodies(slide) if not ph.text_frame.text.strip()]
    assert tables[0].left + tables[0].width <= prs.slide_width


def test_restyle_keeps_content_and_takes_the_design(tmp_path):
    ws = S.Workspace(tmp_path)
    src = S.run_tool(ws, "create_presentation", {"filename": "plain", "title": "Deck", "subtitle": "Q4",
                                                   "slides": SLIDES})["file"]
    _themed_template(ws.uploads / "brand.pptx", "Georgia")
    r = S.run_tool(ws, "restyle_presentation", {"filename": src, "design": "brand.pptx"})
    assert r["ok"] and "on the design of brand.pptx" in r["summary"], r
    out = pptx.Presentation(str(ws.outputs / r["file"]))
    assert _theme_font(out) == "Georgia"
    assert [s.shapes.title.text for s in out.slides] == ["Deck", "Plan", "Costs", "Then and now", "Part two"]
    assert out.slides[1].notes_slide.notes_text_frame.text == "say it slowly"
    text = S.extract(ws.outputs / r["file"])
    for want in ("- First", "  - detail", "| Rent | 1200 |", "before", "after", "Q4"):
        assert want in text, want
    r3 = S.run_tool(ws, "restyle_presentation", {"filename": src})
    assert not r3["ok"] and "no design to apply" in r3["summary"]


def test_rewrite_text_in_place_keeps_formatting(tmp_path):
    from pptx.dml.color import RGBColor
    from pptx.util import Pt

    ws = S.Workspace(tmp_path)
    src = S.run_tool(ws, "create_presentation", {"filename": "en", "title": "Deck", "slides": SLIDES[:2]})["file"]
    prs = pptx.Presentation(str(ws.outputs / src))
    run = prs.slides[1].shapes.title.text_frame.paragraphs[0].runs[0]
    run.font.bold, run.font.size, run.font.color.rgb = True, Pt(40), RGBColor(0xC0, 0x00, 0x00)
    prs.save(ws.outputs / src)

    listing = S.run_tool(ws, "read_presentation_text", {"filename": src})["summary"]
    assert "[2.1] (title) Plan" in listing and "(notes) say it slowly" in listing and "(cell) Rent" in listing
    fr = {"1.1": "Présentation", "2.1": "Plan d'action", "2.2": "Premier", "2.3": "détail", "2.4": "à dire lentement",
          "3.1": "Coûts", "3.2": "Article", "9.9": "nowhere"}
    r = S.run_tool(ws, "rewrite_presentation_text", {"filename": src, "new_filename": "fr", "segments": fr})
    assert r["ok"] and "Unknown ids (ignored): 9.9" in r["summary"], r
    t = pptx.Presentation(str(ws.outputs / r["file"])).slides[1].shapes.title.text_frame.paragraphs[0].runs[0]
    assert t.text == "Plan d'action" and t.font.bold and t.font.size == Pt(40) and str(t.font.color.rgb) == "C00000"


# -- layouts: codified templates -------------------------------------------------------------

def _team_pptx(path: Path):
    prs = pptx.Presentation()
    names = {"Title Slide": "Cover - Logo Band, Teal", "Title and Content": "Plain Text Page - Light",
             "Section Header": "Chapter Break, Navy", "Two Content": "Words or picture - 2 col",
             "Picture with Caption": "Text with standard photo"}
    for lay in prs.slide_layouts:
        if lay.name in names:
            lay._element.cSld.set("name", names[lay.name])
    for i in range(3):
        s = prs.slides.add_slide(prs.slide_layouts[1])
        s.shapes.title.text = f"Sample {i}"
    prs.save(path)


def test_pptx_codify_and_fill_checks_and_fixes(tmp_path):
    ws = S.Workspace(tmp_path)
    tpl = ws.uploads / "Team.pptx"
    _team_pptx(tpl)
    _png(ws.uploads / "photo.png")
    spec = T.codify_pptx(tpl)
    ids = {lay["id"]: lay for lay in spec["layouts"]}
    basic = ids["plain-text-page-light"]
    assert [s["name"] for s in basic["slots"]] == ["title", "body"] and basic["slots"][1]["max_items"] >= 5
    many = [f"point {i}" for i in range(int(basic["slots"][1]["max_items"] * 2.2))]
    r = S.run_tool(ws, "fill_presentation_template", {"template": "Team.pptx", "filename": "filled", "slides": [
        {"layout": "cover-logo-band-teal", "title": "Atlas-1", "subtitle": ""},
        {"layout": "plain-text-page-light", "title": "What it does " * 12, "body": ["speech", "  in 22 languages"]},
        {"layout": "plain-text-page-light", "title": "All the points", "body": many, "notes": "go slow"},
        {"layout": "chapter-break", "title": "Results", "colour": "pink"},
        {"layout": "text-with-standard-photo", "title": "A picture", "image": "photo.png", "body": ["caption text"]},
        {"layout": "no-such-layout", "title": "Fallback"}]})
    assert r["ok"], r
    sm = r["summary"]
    assert "title shrunk to" in sm and "continued on a new slide" in sm and "empty placeholder" in sm, sm
    assert "has no slot 'colour'" in sm and "no layout 'no-such-layout'" in sm, sm
    out = pptx.Presentation(str(ws.outputs / r["file"]))
    titles = [s.shapes.title.text if s.shapes.title is not None else "" for s in out.slides]
    assert "All the points (cont.)" in titles and "Sample 0" not in titles
    text = S.extract(ws.outputs / r["file"])
    assert "  - in 22 languages" in text and "Notes: go slow" in text


def test_docx_fill_points_and_fill(tmp_path):
    from docx import Document

    ws = S.Workspace(tmp_path)
    doc = Document()
    doc.sections[0].header.paragraphs[0].text = "Prepared for {{client}}"
    p = doc.add_paragraph()
    p.add_run("Dear {{name}}, ").bold = True
    p.add_run("your project {{pro")
    p.add_run("ject}} starts soon.")
    doc.add_heading("Summary", 1)
    doc.add_paragraph("Sample summary text to replace.")
    doc.add_heading("Contacts", 1)
    doc.add_paragraph("{{contact}}")
    doc.save(ws.uploads / "Letter.docx")
    spec = T.codify_docx(ws.uploads / "Letter.docx")
    assert {f["name"] for f in spec["fields"]} == {"client", "name", "project", "contact"}
    assert T.is_fill_template(ws.uploads / "Letter.docx") and "fill_document_template" in S.extract(ws.uploads / "Letter.docx")
    r = S.run_tool(ws, "fill_document_template", {"template": "Letter.docx", "filename": "letter_acme", "fields": {
        "client": "ACME", "name": "Priya", "project": "Atlas pilot"},
        "sections": {"Summary": "The pilot covers **22 languages**.\n\n- ASR\n- TTS"}})
    assert r["ok"] and "still unfilled: contact" in r["summary"], r
    d = Document(str(ws.outputs / r["file"]))
    assert d.sections[0].header.paragraphs[0].text == "Prepared for ACME"
    body = "\n".join(p.text for p in d.paragraphs)
    assert "Dear Priya, your project Atlas pilot starts soon." in body and d.paragraphs[0].runs[0].bold
    assert "Sample summary text" not in body and "The pilot covers 22 languages." in body


def test_xlsx_fill_points_and_fill(tmp_path):
    from openpyxl import Workbook, load_workbook
    from openpyxl.styles import Font
    from openpyxl.worksheet.table import Table

    ws = S.Workspace(tmp_path)
    wb = Workbook()
    sheet = wb.active
    sheet.title = "Budget"
    sheet["A1"], sheet["A2"], sheet["D1"] = "Project:", "Owner:", "Date: {{date}}"
    sheet["A4"], sheet["B4"], sheet["C4"] = "Item", "Cost", "Notes"
    for r_, (a, b) in enumerate([("sample", 1), ("sample", 2)], start=5):
        sheet.cell(row=r_, column=1, value=a)
        c = sheet.cell(row=r_, column=2, value=b)
        c.number_format, c.font = '"$"#,##0', Font(bold=True)
    sheet.add_table(Table(displayName="Costs", ref="A4:C6"))
    sheet["E1"] = "=SUM(B5:B20)"
    wb.save(ws.uploads / "Budget.xlsx")
    r = S.run_tool(ws, "fill_spreadsheet_template", {"template": "Budget.xlsx", "filename": "q1", "cells": {
        "Project": "Atlas pilot", "Owner:": "Priya", "date": "2026-12-01"},
        "tables": {"Costs": [["GPUs", "1200", "rented"], ["Data", 300, ""], ["Travel", 150, "two trips"]]}})
    assert r["ok"] and "Costs: 3 row(s), range now A4:C7" in r["summary"], r
    b = load_workbook(ws.outputs / r["file"])["Budget"]
    assert b["B1"].value == "Atlas pilot" and b["D1"].value == "Date: 2026-12-01"
    assert b["B7"].number_format == '"$"#,##0' and b["E1"].value == "=SUM(B5:B20)"


def test_names_with_copy_numbers_and_paths_are_found(tmp_path):
    ws = S.Workspace(tmp_path / "docs", search=(tmp_path / "Desktop",),
                     resolve=lambda raw: (Path(raw).expanduser().resolve()
                                          if str(Path(raw).expanduser().resolve()).startswith(str(tmp_path)) else None))
    (tmp_path / "Desktop").mkdir()
    _team_pptx(ws.outputs / "Team Template.pptx")
    dup = S.unique_path(ws.outputs, "Team Template.pptx")
    _team_pptx(dup)
    assert ws.find("Team Template (2).pptx") == dup and ws.find("../Team Template (2).pptx") == dup
    _team_pptx(tmp_path / "Desktop" / "Board.pptx")
    assert ws.find("Board.pptx") == tmp_path / "Desktop" / "Board.pptx"          # an allowed folder, by name
    assert ws.find(str(tmp_path / "Desktop" / "Board.pptx")) == tmp_path / "Desktop" / "Board.pptx"
    assert ws.find("/etc/hosts") is None                                           # outside: never


def test_layout_mode_gives_only_the_fill_guide(tmp_path):
    ws = S.Workspace(tmp_path)
    big = pptx.Presentation()
    for i in range(30):
        sl = big.slides.add_slide(big.slide_layouts[1])
        sl.shapes.title.text = f"Sample slide {i}"
    big.save(ws.outputs / "Team.pptx")
    read = S.extract(ws.outputs / "Team.pptx", mode="read")
    layout = S.extract(ws.outputs / "Team.pptx", mode="layout")
    assert "Sample slide 29" in read
    assert "This file is a layout" in layout and "fill_presentation_template" in layout and "Sample slide" not in layout


# -- the agent: when the tools are offered, approvals, where files go ---------------------

def office_settings(tmp_path, offer="auto"):
    from localcua.config import Settings

    s = Settings()
    s.agent.scout_sites = "off"
    s.permissions.allowed_paths = [str(tmp_path / "Documents")]
    s.office.folder = str(tmp_path / "Documents" / "localcua")
    s.office.offer = offer
    return s


def tool_names(request):
    return {t["function"]["name"] for t in request["tools"]}


def test_document_tools_come_with_document_tasks(make_session, skills, tmp_path):
    skills.seed_starters()
    s = office_settings(tmp_path)
    session, client, *_ = make_session([call("answer", content="ok"), call("answer", content="ok"),
                                        call("answer", content="ok")], settings=s)
    session.send("open Notes and write hello")
    assert not tool_names(client.requests[0]) & {"create_presentation", "read_document"}
    assert "office-documents" not in client.requests[0]["messages"][0]["content"]  # no tools, no skill
    session.send("make a 5 slide deck about our pilot")
    assert {"create_presentation", "create_word_document", "create_spreadsheet", "read_document",
            "fill_presentation_template", "describe_template"} <= tool_names(client.requests[1])
    task = [m for m in client.requests[1]["messages"] if m["role"] == "user" and isinstance(m["content"], str)][-1]
    assert "Skill office-documents" in task["content"]  # the skill arrives with the tools
    session.send("make it shorter")  # a follow-up in the same chat keeps them
    assert "create_presentation" in tool_names(client.requests[2])

    s = office_settings(tmp_path, offer="always")
    session, client, *_ = make_session([call("answer", content="ok")], settings=s)
    session.send("open Notes")
    assert "create_word_document" in tool_names(client.requests[0])
    s.office.enabled = False
    session, client, *_ = make_session([call("answer", content="ok")], settings=s)
    session.send("make a deck")
    assert "create_presentation" not in tool_names(client.requests[0])


def test_the_agent_saves_a_deck_after_you_approve_it(make_session, tmp_path):
    s = office_settings(tmp_path)
    channel = RecordingChannel(approve=True)
    session, client, computer, _ = make_session([
        call("create_presentation", filename="pilot", title="Pilot results",
             slides=[{"title": "What we did", "bullets": ["22 languages", "3 sites"]},
                     {"title": "Costs", "layout": "table", "table": [["Item", "Cost"], ["GPUs", "1200"]]}]),
        call("read_document", filename="pilot.pptx"),
        call("answer", content="Saved pilot.pptx."),
    ], settings=s, channel=channel)
    session.send("make a deck about the pilot")
    saved = tmp_path / "Documents" / "localcua" / "pilot.pptx"
    assert saved.is_file() and computer.actions == []
    title, detail = channel.approvals[0]
    assert title.startswith("create_presentation: Write files") and "- What we did" in detail and "- Costs" in detail
    made, read = [m["content"] for m in client.requests[-1]["messages"] if m["role"] == "tool"]
    assert f"Saved to {saved}" in made
    assert "## Slide 2: What we did" in read and "| GPUs | 1200 |" in read
    assert [e["path"] for e in channel.events if e["type"] == "file"] == [str(saved)]


def test_declined_or_outside_the_allowed_folders_nothing_is_written(make_session, tmp_path):
    s = office_settings(tmp_path)
    channel = RecordingChannel(approve=False)
    session, client, *_ = make_session([
        call("create_word_document", filename="memo", content="# Memo"),
        call("answer", content="no"),
    ], settings=s, channel=channel)
    session.send("write a memo document")
    assert not (tmp_path / "Documents" / "localcua").exists() or not list((tmp_path / "Documents" / "localcua").iterdir())

    s = office_settings(tmp_path)
    s.office.folder = str(tmp_path / "Elsewhere")
    session, client, *_ = make_session([
        call("create_word_document", filename="memo", content="# Memo"),
        call("read_document", filename="/etc/hosts"),
        call("answer", content="no"),
    ], settings=s)
    session.send("write a memo document")
    made, read = [m["content"] for m in client.requests[-1]["messages"] if m["role"] == "tool"]
    assert made.startswith("Not done: the documents folder") and not (tmp_path / "Elsewhere").exists()
    assert read.startswith("Not done: the documents folder") or "No file named" in read


def test_the_agent_reads_a_file_by_its_path_in_an_allowed_folder(make_session, tmp_path):
    from docx import Document

    s = office_settings(tmp_path)
    (tmp_path / "Documents").mkdir()
    doc = Document()
    doc.add_heading("Board minutes", 1)
    doc.add_paragraph("Budget approved.")
    doc.save(tmp_path / "Documents" / "minutes.docx")
    session, client, *_ = make_session([
        call("read_document", filename=str(tmp_path / "Documents" / "minutes.docx")),
        call("read_document", filename="minutes.docx"),  # by name: the allowed folders are searched
        call("answer", content="Budget approved."),
    ], settings=s)
    session.send("summarise the minutes.docx report")
    by_path, by_name = [m["content"] for m in client.requests[-1]["messages"] if m["role"] == "tool"]
    assert "Budget approved." in by_path and "Budget approved." in by_name
