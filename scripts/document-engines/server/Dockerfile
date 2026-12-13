# Pass a pinned glibc base with Node 26, Python 3 and dpkg-deb. No network install.
ARG BASE
FROM ${BASE} AS extract
USER root
COPY go.deb /tmp/go.deb
RUN echo "cd9555efd42d67a45448be023c3b5f08a43f4e2ada88d1c77fca0e8fc625e36d  /tmp/go.deb" | sha256sum -c - \
 && dpkg-deb -x /tmp/go.deb /tmp/pkg \
 && mkdir /engine \
 && cd /tmp/pkg/opt/GenOffice/resources \
 && cp -a cli native wasm /engine/

FROM ${BASE}
USER root
COPY --from=extract /engine/ /engine/
COPY worker.py /engine/worker.py
WORKDIR /tmp
ENV HOME=/tmp
USER 1001:1001
ENTRYPOINT ["python3", "/engine/worker.py"]
