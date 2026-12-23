"""Office documents add-on: Word, PowerPoint and Excel tools for the agent (see documents.py)."""

import importlib.util
import re

LIBRARIES = ("docx", "pptx", "openpyxl")

# A task that mentions these gets the document tools ("auto" in Settings > Documents).
DOCUMENT_WORDS = re.compile(
    r"\b(word|docx?|documents?|report|memo|letter|brief|proposal|minutes|powerpoint|pptx?|slides?|deck|"
    r"presentation|excel|xlsx|spreadsheets?|workbook|sheet|budget|template|layout|restyle|translate)\b"
    r"|\.(docx|pptx|xlsx)\b", re.I)


def mentions_documents(text: str) -> bool:
    return bool(DOCUMENT_WORDS.search(text or ""))


def available() -> bool:
    """python-docx, python-pptx and openpyxl are installed (pip install 'localcua[office]')."""
    return all(importlib.util.find_spec(m) is not None for m in LIBRARIES)
