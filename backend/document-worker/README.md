# Document reader

The chat backend sends a single, validated document on standard input. The child process returns Markdown and a warning count over stdout. It receives no service credentials. Models use the existing PDF text reader. OCR is optional. Install Poppler (pdftoppm), Tesseract and place eng.traineddata and kor.traineddata under .venv/models to enable it locally. For the container image set DOCUMENT_OCR_ENABLED=true. PDF pages 1–100 are checked for raster image objects without extractable text. At most eight scanned pages are processed per document. Embedded figures on pages with text and inline images are outside this pass. OCR output always requires checking figures against the original. No image or text cache is persisted by the parser.

For local development use Node 22 on PATH and run these commands in this directory.

```sh
uv venv --python 3.12
uv pip install --require-hashes -r requirements.txt
npm ci --ignore-scripts --no-audit
```

For a network-isolated parser, build the container with `docker build -t moldy-document-reader:4.25.82 .` and set `DOCUMENT_WORKER_IMAGE=moldy-document-reader:4.25.82` on a backend with an available container runtime. Production does not use the local Python environment. The Docker CLI and the built image must be available to the service account. Do not mount a privileged runtime socket in a web container.

The upload form reads `/api/documents/capabilities`. The service limits concurrency to two per backend process and records transitions in run metadata. The conversation run owns each parse. A PostgreSQL row lock protects claims. The lease lasts 60 seconds and renews every 15 seconds. A timeout or worker process exit with code 137 or 143 triggers one fresh attempt. A recovered chat run can replace an expired attempt, and late results are discarded. Extraction output lives in the requesting process. There is no independent cross-run result cache or queue daemon. Disabling the image in production removes Office and Hangul from the upload list without rewriting saved files.
