FROM python:3.12-slim
COPY *.whl /wheels/
COPY SHA256SUMS /wheels/
RUN cd /wheels && sha256sum -c SHA256SUMS && pip install --disable-pip-version-check --no-index --find-links /wheels skillspector==2.14.0
USER 65534:65534
ENTRYPOINT ["skillspector"]
