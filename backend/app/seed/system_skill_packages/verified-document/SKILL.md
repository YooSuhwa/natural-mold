---
name: verified-document
description: Generate and check a new Word, Excel, PowerPoint or Hangul file from a finished draft in a private chat.
version: 1.3.0
---

Use only for new files. For questions, edits, conversions and patent forms, use the corresponding existing tools. Preserve names, dates, missing values and quantities. Ask about missing facts. Never send credentials. Do not invent shares, names, figures or sources.

Write one UTF-8 JSON object (up to 24 KiB) in the current conversation at `/conversations/<thread_id>/.moldy-work/draft.json`. Use a short title without an extension (Korean letters, Latin letters, digits, spaces or hyphens). Choose one shape.

- Word — `{"title":"공지","document":{"kind":"docx","paragraphs":["내용"]}}`. Optionally add one plain table inside document, for example `"table":{"headers":["코드","담당"],"rows":[["00123",""]]}`. For tables at specific paragraph positions, use `"tables":[{"after_paragraph":1,"headers":["지역","수량"],"rows":[["서울","120"]]}]`. Count body paragraphs from 1, excluding the title. Use up to 8 tables in strictly increasing paragraph order. Use either `table` or `tables`. Use 1–6 nonempty headings and 1–49 equal-width data rows. Keep all cells as strings (up to 120 characters), including empty strings and leading zeros. Avoid markup, pipes, line breaks and outer whitespace.
- PowerPoint — `{"title":"안내","document":{"kind":"pptx","slides":[{"title":"일정","lines":["확인할 내용"]}]}}`. Each slide has a title up to 22 characters and up to five lines of 30 characters each. With slide charts enabled, one line may accompany a single column series on that slide. Add `"chart":{"name":"수량","categories":["서울","대전"],"values":[120,85]}` inside that slide. Supply 2–6 distinct categories with matching integer values from 0 to 999999 and a positive maximum. Use Korean or Latin letters, digits, hyphens and underscores for labels up to 10 characters. If unavailable, ask before omitting a requested chart.
- Excel — `{"title":"내역","document":{"kind":"xlsx","sheet":"내역","rows":[["수량","단가","금액"],[2,1000,{"formula":"A2*B2"}]]}}`. Use integers, text, null or explicit multiplication and SUM formulas without a leading equals sign.
  For a requested column chart in an enabled environment, add e.g. `"chart":{"title":"출고 현황","series":2,"end_row":4}` inside the Excel document. The first row is the header. Use 2–12 distinct names in column A and integers in B, or B and C for two series. Use equal row widths up to six columns. Set end_row to the last data row, excluding the optional final total. Only include related, comparable series the user asked for. If the worker cannot produce a verified chart, tell the user and ask before omitting it.
- Hangul — `{"title":"기록","document":{"kind":"hwpx","paragraphs":["내용"],"headers":["항목","값"],"rows":[["담당",""]]}}`. Keep empty cells and equal row lengths. The table is optional.

Request approval with `python scripts/prepare.py --input .moldy-work/draft.json` via execute_in_skill. Never run a renderer directly. The host checks the result before publishing it in the conversation. On a transient failure, retry the same input under the same title. Report errors and do not claim a file exists until the artifact is visible. Use examples only when specifically asked for a sample.
