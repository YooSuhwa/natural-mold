from __future__ import annotations

import asyncio
from contextvars import ContextVar
from dataclasses import replace
from typing import Any
from uuid import uuid4

import httpx
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool
from pydantic import BaseModel, PrivateAttr

from app.agent_runtime.write_failure import WriteFailureText
from app.chat_recovery.review_dispatch import ReviewedDispatch
from app.tool_gateway.contracts import (
    PreparedCall,
    ToolCallContext,
    ToolDescriptor,
    ToolGateway,
    ToolResult,
)
from app.tool_gateway.results import failure_message, refused
from app.tools.keys import ToolRef, attach_tool_ref
from app.tools.risk import attach_tool_risk

type _Invocation = tuple[str | None, RunnableConfig | None, dict[str, Any] | None]
_invocation: ContextVar[_Invocation] = ContextVar("gateway_invocation", default=(None, None, None))


class _CallFailed(Exception):
    def __init__(self, result: ToolResult) -> None:
        super().__init__(result.content)
        self.result = result
        self.response = httpx.Response(result.http_status) if result.http_status else None

    def __str__(self) -> str:
        kind = self.result.write_failure if self.result.may_have_run else None
        return WriteFailureText.from_error(super().__str__(), kind)


class GatewayTool(ReviewedDispatch, BaseTool):
    _descriptor: ToolDescriptor = PrivateAttr()
    _gateway: ToolGateway = PrivateAttr()
    _ctx: ToolCallContext = PrivateAttr()

    def __init__(
        self,
        descriptor: ToolDescriptor,
        gateway: ToolGateway,
        ctx: ToolCallContext,
        *,
        metadata: dict[str, Any] | None = None,
        return_direct: bool = False,
        args_schema: type[BaseModel] | None = None,
    ) -> None:
        super().__init__(
            name=descriptor.call_name,
            description=descriptor.description,
            args_schema=args_schema or dict(descriptor.input_schema),
            metadata=metadata,
            return_direct=return_direct,
            response_format="content_and_artifact",
        )
        self._descriptor = descriptor
        self._gateway = gateway
        self._ctx = ctx
        if descriptor.connection_requirement is None:
            attach_tool_ref(self, ToolRef(descriptor.resource_key, descriptor.source_name))
            attach_tool_risk(self, descriptor.risk)

    @property
    def descriptor(self) -> ToolDescriptor:
        return self._descriptor

    @property
    def approval_account(self) -> ToolCallContext:
        return ToolCallContext(
            agent_id=self._ctx.agent_id,
            credential_subject_user_id=self._ctx.credential_subject_user_id,
        )

    @property
    def approval_profile_id(self) -> str | None:
        return self._ctx.profile_id

    def on_auth_rejection(self, handler: Any) -> None:
        if setter := getattr(self._gateway, "on_auth_rejection", None):
            setter(handler)

    async def ainvoke(
        self,
        input: Any,
        config: RunnableConfig | None = None,
        **kwargs: Any,
    ) -> Any:
        is_call = isinstance(input, dict) and input.get("type") == "tool_call"
        call_id = input.get("id") if is_call else None
        if is_call:
            if not isinstance(call_id, str) or not call_id:
                return failure_message(refused("invalid_arguments"), self.name, None)
            if input.get("name") not in (self.name, *self.descriptor.aliases):
                return failure_message(refused("tool_unavailable"), self.name, call_id)
            if not isinstance(input.get("args"), dict):
                return failure_message(refused("invalid_arguments"), self.name, call_id)
        token = _invocation.set((call_id, config, input["args"] if is_call else None))
        try:
            return await super().ainvoke(input, config=config, **kwargs)
        except _CallFailed as error:
            return failure_message(error.result, self.name, call_id)
        finally:
            _invocation.reset(token)

    def _to_args_and_kwargs(
        self, tool_input: str | dict[str, Any], tool_call_id: str | None
    ) -> tuple[tuple[str, ...], dict[str, Any]]:
        if isinstance(tool_input, str) and isinstance(self.args_schema, type):
            fields = tuple(self.args)
            if len(fields) == 1:
                tool_input = {fields[0]: tool_input}
        if not isinstance(tool_input, dict):
            raise _CallFailed(refused("invalid_arguments"))
        try:
            return super()._to_args_and_kwargs(tool_input, tool_call_id)
        except (ValueError, TypeError):
            raise _CallFailed(refused("invalid_arguments")) from None

    async def _arun(self, *args: Any, **kwargs: Any) -> tuple[Any, Any]:
        call_id, config, asked = _invocation.get()
        if self.descriptor.executor == "workflow" and not call_id:
            raise _CallFailed(refused("invalid_arguments"))
        config = config or self._ctx.config
        run_id = (config or {}).get("configurable", {}).get("moldy_run_id")
        ctx = replace(
            self._ctx, run_id=run_id if isinstance(run_id, str) else self._ctx.run_id, config=config
        )
        call = PreparedCall(self.descriptor, call_id or str(uuid4()), kwargs, asked)
        result = await self._gateway.execute(ctx, call)
        if result.outcome != "success":
            raise _CallFailed(result)
        return result.content, result.artifact

    def _run(self, *args: Any, **kwargs: Any) -> tuple[Any, Any]:
        return asyncio.run(self._arun(*args, **kwargs))
