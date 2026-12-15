ARG BASE
FROM ${BASE}
USER root
COPY deps/ /engine/deps/
COPY studio/ /engine/studio/
COPY rhwp/ /engine/rhwp/
COPY import/ /engine/import/
COPY fonts/ /engine/fonts/
COPY hangul_pdf.py hangul_figures.py printed_pages.py export-pdf.mjs import-word.mjs worker.py pdf_fields.py image-evidence.mjs verify-positions.mjs reopen.mjs /engine/
ENV PYTHONPATH=/engine/deps PYTHONDONTWRITEBYTECODE=1 HOME=/tmp
WORKDIR /tmp
USER 1001:1001
RUN python3 -c "import pypdfium2, pypdf; from PIL import Image"
ENTRYPOINT ["python3", "/engine/worker.py"]
