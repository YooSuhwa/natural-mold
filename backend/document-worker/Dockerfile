FROM node:22-bookworm-slim AS parser
WORKDIR /worker
COPY package*.json ./
RUN npm ci --ignore-scripts --omit=dev
FROM python:3.12-slim-bookworm
WORKDIR /worker
RUN apt-get update && apt-get install -y --no-install-recommends poppler-utils tesseract-ocr-eng tesseract-ocr-kor tesseract-ocr && rm -rf /var/lib/apt/lists/*
COPY ocr.sha256 ./
RUN sha256sum -c ocr.sha256
COPY --from=parser /usr/local/bin/node /usr/local/bin/node
COPY --from=parser /worker/node_modules ./node_modules
COPY requirements.txt ./
RUN pip install --no-cache-dir --require-hashes -r requirements.txt
COPY parse.py serve.py ./
RUN install -d -m 0770 -o 65534 -g 65534 /run/documents
USER 65534:65534
ENTRYPOINT ["python","-I","/worker/parse.py"]
