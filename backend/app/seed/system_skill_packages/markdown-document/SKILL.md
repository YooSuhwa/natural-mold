---
name: markdown-document
description: Create a new downloadable Markdown document from a finished draft.
version: 1.0.0
---

Use for a **new file**. For a question about a file, read it. For changes to an existing
version, use the editor's proposal flow. Do not overwrite an existing document.

1. Prepare the requested content, preserving supplied facts and links. Ask for essential
   missing information. Write a JSON object with one string field `markdown` to
   `/conversations/<thread_id>/.moldy-work/notice.json`. Keep drafts and images used
   for checking in that hidden directory. Do not create a second visible copy.
2. Run `python scripts/generate.py --input .moldy-work/notice.json --output notice.md`
   with a descriptive filename. The input path is relative to the outputs directory.
   For an explicit example only, use `--input examples/notice.json`.
3. On a transient error retry with the exact same name and content. For a conflict,
   ask for a different name. Never claim success on failure. Let the conversation's
   artifact card present the finished file.
