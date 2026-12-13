FROM node:22-bookworm-slim AS parser
WORKDIR /worker
COPY package*.json ./
RUN npm ci --ignore-scripts --omit=dev
COPY ocr.sha256 ./
COPY ocr-models/ /models/
RUN KORDOC_MODEL_CACHE=/models node node_modules/kordoc/dist/cli.js check-ocr-models && sha256sum -c ocr.sha256
FROM python:3.12-slim-bookworm
WORKDIR /worker
RUN apt-get update && apt-get install -y --no-install-recommends poppler-utils && rm -rf /var/lib/apt/lists/*
COPY --from=parser /models /models
COPY --from=parser /usr/local/bin/node /usr/local/bin/node
COPY --from=parser /worker/node_modules ./node_modules
COPY requirements.txt ./
RUN pip install --no-cache-dir --require-hashes -r requirements.txt
COPY parse.py serve.py ./
RUN install -d -m 0770 -o 65534 -g 65534 /run/documents
USER 65534:65534
ENTRYPOINT ["python","-I","/worker/parse.py"]
