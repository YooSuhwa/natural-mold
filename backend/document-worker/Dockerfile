FROM node:22-bookworm-slim AS parser
WORKDIR /worker
COPY package*.json ./
RUN npm ci --ignore-scripts --omit=dev
FROM python:3.12-slim-bookworm
WORKDIR /worker
COPY --from=parser /usr/local/bin/node /usr/local/bin/node
COPY --from=parser /worker/node_modules ./node_modules
COPY requirements.txt ./
RUN pip install --no-cache-dir --require-hashes -r requirements.txt
COPY parse.py ./
USER 65534:65534
ENTRYPOINT ["python","-I","/worker/parse.py"]
