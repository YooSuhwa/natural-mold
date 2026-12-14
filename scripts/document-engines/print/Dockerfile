ARG BASE=debian:trixie-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0
ARG GUEST=linux/amd64
FROM --platform=${GUEST} ${BASE} AS guest
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends busybox-static kmod xauth xvfb nodejs python3-minimal fonts-nanum libgtk-3-0t64 libnotify4 libnss3 libxss1 libxtst6 libatspi2.0-0t64 libuuid1 libsecret-1-0 libasound2t64 libgbm1 libxkbcommon0 libxshmfence1 xdg-utils procps util-linux && node -v
RUN apt-get download linux-image-cloud-amd64 && name=$(dpkg-deb -f linux-image-cloud-*.deb Depends|cut -d' ' -f1) && apt-get download "$name" && dpkg-deb -x "$name"_*.deb / && depmod $(ls /lib/modules) && rm *.deb && rm -rf /var/lib/apt/lists/*
COPY go.deb /tmp/go.deb
RUN echo 'cd9555efd42d67a45448be023c3b5f08a43f4e2ada88d1c77fca0e8fc625e36d  /tmp/go.deb'|sha256sum -c - && dpkg -i /tmp/go.deb && useradd -d /tmp/user -u 1001 -M editor && fc-cache -f && rm /tmp/go.deb
FROM ${BASE} AS tools
RUN apt-get update && apt-get install -y --no-install-recommends qemu-system-x86 seabios e2fsprogs cpio python3-minimal && rm -rf /var/lib/apt/lists/*
FROM tools AS disk
RUN apt-get update && apt-get install -y --no-install-recommends kmod xz-utils
COPY --from=guest / /guest/
COPY prepare.sh slide_export.py init /
RUN python3 /slide_export.py && bash /prepare.sh
FROM tools AS renderer
COPY --from=disk /out/ /vm/
COPY job.py boot /payload/
RUN cd /payload && chmod 755 boot && find . -print0 | cpio --null -o -H newc >> /vm/start
COPY worker.py /vm/
USER 1001:1001
WORKDIR /tmp
ENTRYPOINT ["python3", "-I", "/vm/worker.py"]
