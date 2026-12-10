# syntax=docker/dockerfile:1
FROM python:3.12-slim

RUN --mount=type=secret,id=extra_ca,required=false \
    if [ -s /run/secrets/extra_ca ]; then \
      cat /etc/ssl/certs/ca-certificates.crt /run/secrets/extra_ca > /tmp/ca.pem \
      && export PIP_CERT=/tmp/ca.pem; \
    fi \
 && pip install --no-cache-dir "fastmcp==4.1.5" "pyjwt==2.15.1" "uvicorn==0.38.0" \
      "httpx2==2.16.0" "cryptography==50.0.2" \
 && rm -f /tmp/ca.pem

RUN useradd --uid 1000 --create-home runtime
COPY mcp-runtime/moldy_mcp_runtime /opt/mcp-runtime/moldy_mcp_runtime
WORKDIR /opt/mcp-runtime
USER runtime

EXPOSE 8096
CMD ["python", "-m", "moldy_mcp_runtime"]
