---
name: office-documents
description: Use when a task asks for a Word document, PowerPoint deck or Excel spreadsheet: write, create, fill a template, restyle, translate or read one.
apps: Microsoft Word, Microsoft PowerPoint, Microsoft Excel, Pages, Keynote, Numbers
sites: 
always: true
enabled: true
tools: create_word_document, create_presentation, create_spreadsheet, read_document
---

Make documents with the tools, not by typing into Word, PowerPoint or Excel on the screen. Each tool writes the whole file in one call and says where it saved it.

Before you write:
- Gather the content first: the user's message, their files (read_document with the file's name or path), or the web. Copy numbers and names exactly.
- To build on a file the user has (a template, a brand deck, a form), call describe_template with its name, then the matching fill_*_template tool with only text and image names. To use a deck only for its look, pass its name as design to create_presentation.

Word (create_word_document): write the body in Markdown: # headings, short paragraphs, - bullets, | tables |. Open with a one-paragraph summary.

PowerPoint (create_presentation):
- One idea per slide: 3 to 6 bullets of at most 12 words each. Put the details in notes.
- Use the "table" layout for numbers and comparisons, "two_column" for before and after or pros and cons, and "section" between parts.
- For more than 8 slides, make the first 8, then call again with append_to set to the file name it gave you.

Excel (create_spreadsheet): the first row of each sheet is the header. Write totals as formulas (=SUM(B2:B9)), not typed results, and use number_formats for money and percentages.

After creating:
- If the tool reports a problem (text too long, unfilled fields, an unknown layout), fix it with one more call.
- When it matters, check the file with read_document. Then answer with the file's path and one line on what is in it.

To change the words of an existing deck without touching its design (to edit or translate it), call read_presentation_text, then rewrite_presentation_text with the ids.
