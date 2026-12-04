"""Return different report bytes for two checked Room inputs over real model HTTP."""

from __future__ import annotations

import json
import secrets

from aiohttp import web

NAME = "result.md"
FIRST = "First approved report draft."
SECOND = "Second report version for the requester only."
FIRST_REQUEST = "검토용 첫 번째 상품 보고서를 작성해주세요."
SECOND_REQUEST = "검토용 두 번째 상품 보고서를 작성해주세요."
MATERIAL_REQUEST = "승인된 자료의 재고 수량만 확인해주세요."
MATERIAL_V1 = "Allowed inventory batch A-0573"
MATERIAL_V2 = "Later inventory batch B-1684"
UNSELECTED = "Unselected inventory batch C-2795"


class FileProvider:
    def __init__(self) -> None:
        self.key = secrets.token_urlsafe(32)
        self.model_sends: list[int] = []
        self.contacts = 0
        self.offered_tool_sets: list[str] = []

    async def respond(self, request: web.Request) -> web.Response:
        if request.headers.get("Authorization") != f"Bearer {self.key}":
            raise web.HTTPUnauthorized()
        self.contacts += 1
        body = await request.json()
        users = [str(m.get("content", "")) for m in body["messages"] if m["role"] == "user"]
        offered = [tool.get("function", {}).get("name") for tool in body.get("tools", [])]
        self.offered_tool_sets.append(
            "none" if not offered else "ask_user" if offered == ["ask_user"] else "unexpected"
        )
        if not users or offered not in ([], ["ask_user"]):
            raise web.HTTPUnprocessableEntity(
                text="Unexpected tools for the Room file fixture agent"
            )
        if any(MATERIAL_REQUEST in user for user in users):
            rendered = json.dumps(body["messages"], ensure_ascii=False)
            if MATERIAL_V1 not in rendered or MATERIAL_V2 in rendered or UNSELECTED in rendered:
                raise web.HTTPUnprocessableEntity(text="The worker sent different source material")
            version, answer = 3, "Checked the selected inventory revision."
        elif SECOND_REQUEST in users[-1]:
            version, answer = 2, SECOND
        elif FIRST_REQUEST in users[-1]:
            version, answer = 1, FIRST
        else:
            raise web.HTTPUnprocessableEntity(
                text="The worker did not send the expected message version"
            )
        self.model_sends.append(version)
        message = {"role": "assistant", "content": answer}
        base = {"id": f"chatcmpl-s17-{len(self.model_sends)}", "created": 1, "model": body["model"]}
        usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        if not body.get("stream"):
            return web.json_response(
                {
                    **base,
                    "object": "chat.completion",
                    "usage": usage,
                    "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
                }
            )
        chunks = [
            {"choices": [{"index": 0, "delta": message, "finish_reason": None}]},
            {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
            {"choices": [], "usage": usage},
        ]
        frames = [
            json.dumps({**base, "object": "chat.completion.chunk", **chunk}) for chunk in chunks
        ]
        return web.Response(
            content_type="text/event-stream",
            text="".join(f"data: {frame}\n\n" for frame in [*frames, "[DONE]"]),
        )
