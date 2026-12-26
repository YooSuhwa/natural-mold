"""``python -m app.llm_authz``: the Compose service ``llm-authz``."""

import logging

import uvicorn

from app.config import settings

from .server import create_app

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    uvicorn.run(
        create_app(),
        host=settings.llm_authz_host,
        port=settings.llm_authz_port,
        access_log=False,
        proxy_headers=False,
        server_header=False,
    )
