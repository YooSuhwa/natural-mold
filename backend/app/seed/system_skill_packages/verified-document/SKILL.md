---
name: verified-document
description: Generate and check a new Word, Excel, PowerPoint or Hangul file from a finished draft in a private chat.
version: 1.0.0
---

Use only for new files. For questions, edits, conversions and patent forms, use the corresponding existing tools. Preserve names, dates, missing values and quantities. Ask about missing facts. Never send credentials. Do not invent shares, names, figures or sources.

Write one UTF-8 JSON object (up to 24 KiB) in the current conversation at `/conversations/<thread_id>/.moldy-work/draft.json`. Use a short title without an extension (Korean letters, Latin letters, digits, spaces or hyphens). Choose one shape.

- Word — `{"title":"공지","document":{"kind":"docx","paragraphs":["내용"]}}`
- PowerPoint — `{"title":"안내","document":{"kind":"pptx","slides":[{"title":"일정","lines":["확인할 내용"]}]}}`. Each slide has a title up to 22 characters and up to five lines of 30 characters each.
- Excel — `{"title":"내역","document":{"kind":"xlsx","sheet":"내역","rows":[["수량","단가","금액"],[2,1000,{"formula":"A2*B2"}]]}}`. Use integers, text, null or explicit multiplication and SUM formulas without a leading equals sign.
- Hangul — `{"title":"기록","document":{"kind":"hwpx","paragraphs":["내용"],"headers":["항목","값"],"rows":[["담당",""]]}}`. Keep empty cells and equal row lengths. The table is optional.

Request approval with `python scripts/prepare.py --input .moldy-work/draft.json` via execute_in_skill. Never run a renderer directly. The host checks the result before publishing it in the conversation. On a transient failure, retry the same input under the same title. Report errors and do not claim a file exists until the artifact is visible. Use examples only when specifically asked for a sample.
