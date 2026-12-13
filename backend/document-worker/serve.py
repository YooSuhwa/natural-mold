import asyncio
import json
import os
import signal
import sys
from contextlib import suppress
from pathlib import Path

SOCKET = Path("/run/documents/reader.sock")
FORMATS = {
    ".hml",
    ".ppt",
    ".xls",
    ".odt",
    ".image",
    ".pdf",
    ".preview",
    ".figure",
    ".docx",
    ".xlsx",
    ".pptx",
    ".hwp",
    ".hwpx",
}


async def parse(data: bytes, suffix: str, pages: list[int]) -> tuple[int, bytes]:
    child = await asyncio.create_subprocess_exec(
        sys.executable,
        "-I",
        str(Path(__file__).with_name("parse.py")),
        suffix,
        *map(str, pages),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        start_new_session=True,
        env={"PATH": os.environ["PATH"], "KORDOC_OFFLINE": "1", "OMP_THREAD_LIMIT": "1"},
    )
    try:
        output, _ = await asyncio.wait_for(child.communicate(data), timeout=56)
        return child.returncode or 0, output
    except TimeoutError:
        return 137, b""
    finally:
        if child.returncode is None:
            with suppress(ProcessLookupError):
                os.killpg(child.pid, signal.SIGKILL)
            await child.wait()


async def receive(reader: asyncio.StreamReader) -> tuple[bytes, str, list[int]]:
    header = json.loads(await reader.readline())
    suffix = header["suffix"]
    size = header["size"]
    pages = header["pages"]
    if isinstance(suffix, str) and suffix.endswith("+ocr"):
        if suffix[:-4] not in FORMATS - {".pdf", ".image", ".preview", ".figure"}:
            raise ValueError
    elif not isinstance(suffix, str) or suffix not in FORMATS:
        raise ValueError
    if type(size) is not int or not 0 < size <= 20 * 1024**2:
        raise ValueError
    if (
        not isinstance(pages, list)
        or len(pages) > 8
        or any(type(n) is not int or not 1 <= n <= 100000 for n in pages)
    ):
        raise ValueError
    if suffix == ".figure" and (len(pages) not in (1, 2) or (len(pages) == 2 and pages[1] > 5)):
        raise ValueError
    if (suffix == ".preview" and len(pages) != 1) or (
        pages and suffix not in {".preview", ".figure", ".pdf"}
    ):
        raise ValueError
    return await reader.readexactly(size), suffix, pages


async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        async with asyncio.timeout(65):
            async with capacity:
                data, suffix, pages = await asyncio.wait_for(receive(reader), timeout=5)
                code, output = await parse(data, suffix, pages)
                writer.write(f"{code}\n".encode() + output)
                await writer.drain()
    except (
        TimeoutError,
        ConnectionError,
        ValueError,
        KeyError,
        TypeError,
        asyncio.IncompleteReadError,
    ):
        return
    finally:
        writer.close()


capacity = asyncio.Semaphore(1)


async def main() -> None:
    async with await asyncio.start_unix_server(serve, SOCKET, limit=1024, backlog=8) as server:
        await server.serve_forever()


if __name__ == "__main__":
    os.umask(0o007)
    if SOCKET.is_socket():
        SOCKET.unlink()
    asyncio.run(main())
