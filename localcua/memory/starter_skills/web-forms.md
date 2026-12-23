---
name: web-forms
description: Use when a task fills in a form on a website: sign up, checkout, contact, application, booking, registration, search filters or account settings.
apps: 
sites: 
always: false
enabled: true
tools: browser_type, browser_select, browser_click
---

Filling in a web form with the browser_* tools:
1. browser_snapshot. Note the fields the task needs and the ones marked required.
2. Fill one field per action:
   - Text, email, number or search field: browser_type ref=N text="..." (it replaces what is there).
   - Dropdown (a combobox with options): browser_select ref=N option="the exact option text from the list".
   - Checkbox or radio button: browser_click ref=N, then check that it shows [x].
   - Date: type it in the format the field shows in its value or placeholder, e.g. 2026-12-03. If a calendar opens instead, click the day.
3. After the last field, read the list again. Every value must be what the task asked for; fix any that are not before going on.
4. Before the final Submit, Pay, Book or Send button: if the task did not say to submit, or the form spends money or contacts someone, call ask_user with a short summary of what will be sent, and wait for the answer.
5. After submitting, look for a confirmation or an error in the new list. On a "required" or "invalid" error, fix that field and submit again.

Never type a password, card number or one-time code, and never invent the user's details (address, phone number, ID). Ask the user for anything the task did not give you.
