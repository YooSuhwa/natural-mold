# Document reader

The chat backend sends a validated document to an isolated reader. The isolated Python launcher calls the pinned Kordoc npm package directly. Kordoc returns Markdown for HWP (3.x and 5.x), HWPX, HML, DOCX, PPT, PPTX, XLS, XLSX and ODT. For PDF it returns native Markdown by original page number. Poppler (pdfimages) identifies image-only pages, including repeated scans. Kordoc’s built-in Korean PP-OCRv5 reads up to eight such pages per request, with a requested page first. Kordoc renders the requested page and sharp scales the JPEG. Image attachments can also supply local OCR text to the model. Compare OCR figures with the original. After scans, pages with native text and images use the remaining OCR budget. Native text is retained. The parser stores no document cache on disk.

Kordoc page quality flags for vector text, damaged text mappings or garbled Hangul add OCR candidates. A short text layer alone does not qualify. A scan without a usable OCR result stays unread. Keep repeated headers and footers so a revision code stays readable on every page. When OCR fails or reaches its page limit on a mixed page, retain the native text and mark the page incomplete. A request covering that page waits for explicit selection of the readable content. A different, complete page can still answer a targeted request.

PPTX reads enable Kordoc chart extraction. The returned text includes supported charts as tables or lists. Remaining parser warnings still mark a partial read and block automatic use of an incomplete working document. Rebuild the reader image or restart the socket worker with this source before enabling slide conversion in chat.

For Office and Hangul, the worker indexes images referenced by Markdown in document order. With OCR enabled it examines the first frame of up to eight distinct images with a combined 20 MiB input budget and includes at most 4,000 characters per figure. A repeated reference keeps its figure number and contributes the OCR excerpt once. A failed scan, skipped image or clipped excerpt makes the read partial. A successfully decoded illustration with no detected text is labeled separately. With range tools enabled a vision model may request one authorized image by number and zoom into a corner or the center. The same image count and byte limits apply to zoom and full views. Crops use the displayed orientation. The worker returns a bounded JPEG. Neither image bytes nor OCR line text are persisted as location metadata. Review locations use percentages relative to the analyzed raster, not to the original paper. Up to three rows per image or page are selected for review, prioritizing confidence below 85% and then numbers, with 24 rows at most. Confidence is a line score, not calibrated document accuracy.

The image checks the detector, recognizer and dictionary against ocr.sha256. On a connected build machine it downloads the pinned models if missing. For a build without access to the model host, run the commands below in advance and keep the verified files in ocr-models/ppocr/. The reader runs with KORDOC_OFFLINE=1 and a read-only model cache. A configured reader failure blocks the affected content. Without a configured or installed reader the legacy PDF text path remains available, without OCR.

For local development install Poppler and Node 22 on PATH and run these commands in this directory. OCR is automatic after installation. Local development checks all three model hashes. Set `DOCUMENT_OCR_ENABLED=false` to disable it.

```sh
uv venv --python 3.12
npm ci --ignore-scripts --no-audit
KORDOC_MODEL_CACHE="$PWD/ocr-models" node node_modules/kordoc/dist/cli.js check-ocr-models
sed 's@/models/@ocr-models/@' ocr.sha256 | shasum -a 256 -c -
```

For a separate reader on Compose, run `docker compose -f docker-compose.yml -f docker-compose.documents.yml up -d --build` from the repository root. This overlay enables Office, Hangul and OCR. Use `backend/.env` for explicit overrides. For a verified editor bundle use [automatic Compose selection](../../scripts/document-engines/README.md). It starts an unprivileged reader without network access. Only a Unix socket volume is shared with the backend and workers. Each request carries bytes, an allowed suffix and optional page or figure indices. Office suffixes can request local OCR with the +ocr modifier. The .figure operation accepts one image number and an optional region index from 1 to 5. The reader runs one isolated child at a time. A child has 56 seconds, the reader allows 65 seconds including queue time and the backend allows 70 seconds. A disconnected worker fails the read. A configured socket takes precedence over the CLI and local parser. The volume contains no documents. Remove the overlay and recreate the client services to disable the reader.

For a network-isolated parser, build the container with `docker build -t moldy-document-reader:4.25.85 .` and set `DOCUMENT_WORKER_IMAGE=moldy-document-reader:4.25.85` on a backend with an available container runtime. Production does not use the local Python environment. The Docker CLI and the built image must be available to the service account. Do not mount a privileged runtime socket in a web container.

The upload form reads `/api/documents/capabilities`. The service limits concurrency to two per backend process and records transitions in run metadata. The conversation run owns each parse. A PostgreSQL row lock protects claims. The lease lasts 60 seconds and renews every 15 seconds. A timeout or worker process exit with code 137 or 143 triggers one fresh attempt. A recovered chat run can replace an expired attempt, and late results are discarded. One process can reuse the same in-flight parse or a successful result for an authorized user with matching source, digest, worker, format and page selection. The process holds up to 32 results of at most 1 MiB each for 60 seconds. The cache and queue are local to the process. Disabling the image in production removes Office and Hangul from the upload list without rewriting saved files.

## Engine updates

Dependabot checks the document worker for Kordoc updates daily once the configuration reaches the default branch. Review the exact dependency and lockfile changes together. The reader workflow builds with the pinned model hashes and runs offline tests. For a manual update use `npm install --ignore-scripts --save-exact kordoc@VERSION` here. Compare native and scanned pages, Korean tables and previously approved excerpts before merging. An OCR model change requires an independent check of the new files and hashes. Rebuild the worker image after changing the lockfile.

## Rollout

Apply migrations through `i107_share_versions` before deploying the backend. Reading, range tools and revisions default to on. Editor features follow the verified installation. Restart each instance after changing an override. Check `/api/documents/capabilities` as a signed-in user after each change.

- Set `DOCUMENT_READ_V2=true` for cross-chat lookup, historical choices and new-chat handoff. With the flag off, new text references retain deferred reading, binary references use their original metadata-only representation, and new partial-read selections are disabled. Previously accepted references retain their original reader. Approvals without an original hash in either the saved request or the attachment record require a fresh upload. An explicit rejection remains possible.
- The reader accepts the default list `DOCUMENT_PARSE_FORMATS=docx,pptx,xlsx,hwp,hwpx,xls,ppt,odt,hml` or a configured subset. Disable OCR on custom workers without the required model files.
- Set `DOCUMENT_RANGE_TOOLS=true` to let the model request specific pages and sheet ranges.
- Set `ARTIFACT_REVISIONS=true` to allow revision proposals and commits. Turning it off blocks new proposals and saves, including pending confirmations. The version history remains readable.

To pause rollout, switch the affected flag off or empty the format list. Preserve the database and stored versions. Downgrading past `i107_share_versions` removes published version pins, so revoke affected links before such a downgrade.
