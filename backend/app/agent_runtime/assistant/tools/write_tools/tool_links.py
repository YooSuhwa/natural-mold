"""Assistant 쓰기 도구 — 도구/MCP 도구 연결 그룹 (add/remove)."""

from __future__ import annotations

from uuid import UUID

from langchain_core.tools import StructuredTool
from sqlalchemy import func, select

from app.agent_runtime.assistant.tools.write_tools.attach_guard import (
    commit_links,
    commit_relinked,
)
from app.agent_runtime.assistant.tools.write_tools.context import (
    WriteToolContext,
    get_agent_with_session,
)
from app.authz.assistant_scope import keep_linkable
from app.authz.scoping import private_scope_predicate, resource_candidates
from app.models.mcp_server import McpServer
from app.models.mcp_tool import AgentMcpToolLink, McpTool
from app.models.tool import AgentToolLink, Tool

_SELECT_ID = (
    "이름이 같은 도구가 있거나 선택한 연결을 확인할 수 없습니다. 목록에서 도구 ID를 선택해 주세요."
)


def _ambiguous(names: list[str]) -> bool:
    normalized = [name.casefold() for name in names]
    return len(set(normalized)) != len(normalized)


def build_tool_link_tools(ctx: WriteToolContext) -> list[StructuredTool]:
    """도구/MCP 도구 연결 도구 4개를 생성한다."""

    async def add_tool_to_agent(
        tool_names: list[str] | None = None, tool_ids: list[UUID] | None = None
    ) -> str:
        """에이전트에 도구를 추가합니다 (배치 지원).

        Args:
            tool_names: 추가할 도구 이름 목록
        """
        async with ctx.session_factory() as session:
            agent = await get_agent_with_session(ctx, session)
            if not agent:
                return "에이전트를 찾을 수 없습니다."

            if bool(tool_names) == bool(tool_ids):
                return _SELECT_ID
            existing = {link.tool_id for link in agent.tool_links}
            selected = set(tool_ids or ())
            lower_names = {n.lower() for n in tool_names or ()}
            condition = (
                Tool.id.in_(selected) if selected else func.lower(Tool.name).in_(lower_names)
            )
            result = await session.execute(
                resource_candidates(
                    select(Tool).where(condition),
                    Tool,
                    ctx.org_context,
                )
            )
            found_tools = await keep_linkable(ctx.org_context, "tool", result.scalars().all())
            if selected:
                if {t.id for t in found_tools} != selected:
                    return _SELECT_ID
            elif _ambiguous([t.name for t in found_tools]):
                return _SELECT_ID
            if not found_tools:
                return "도구를 찾을 수 없습니다."
            found_tools = [t for t in found_tools if t.id not in existing]
            if not found_tools:
                return "모든 도구가 이미 추가되어 있습니다."
            for t in found_tools:
                agent.tool_links.append(AgentToolLink(tool_id=t.id))
            ids = [t.id for t in found_tools]
            if refused := await commit_links(session, ctx.org_context, agent.id, tool_ids=ids):
                return refused

            added = [t.name for t in found_tools]
            return f"도구 추가 완료: {', '.join(added)}"

    async def remove_tool_from_agent(
        tool_names: list[str] | None = None, tool_ids: list[UUID] | None = None
    ) -> str:
        """에이전트에서 도구를 제거합니다 (배치 지원).

        Args:
            tool_names: 제거할 도구 이름 목록
        """
        async with ctx.session_factory() as session:
            agent = await get_agent_with_session(ctx, session)
            if not agent:
                return "에이전트를 찾을 수 없습니다."

            if bool(tool_names) == bool(tool_ids):
                return _SELECT_ID
            selected = set(tool_ids or ())
            lower_names = {n.lower() for n in tool_names or ()}
            targets = [
                link
                for link in agent.tool_links
                if link.tool and (link.tool_id in selected or link.tool.name.lower() in lower_names)
            ]
            removed = [link.tool.name for link in targets]
            if (selected and {link.tool_id for link in targets} != selected) or (
                not selected and _ambiguous(removed)
            ):
                return _SELECT_ID
            if not targets:
                return "해당 도구가 에이전트에 없습니다."
            for link in targets:
                await session.delete(link)
            await commit_relinked(session, ctx.org_context, agent.id)
            return f"도구 제거 완료: {', '.join(removed)}"

    async def add_mcp_tool_to_agent(
        mcp_tool_names: list[str] | None = None, mcp_tool_ids: list[UUID] | None = None
    ) -> str:
        """에이전트에 MCP 도구를 추가합니다 (배치 지원).

        Args:
            mcp_tool_names: 추가할 MCP 도구 이름 목록 (서버명 아님 — 도구명).
        """
        async with ctx.session_factory() as session:
            agent = await get_agent_with_session(ctx, session)
            if not agent:
                return "에이전트를 찾을 수 없습니다."

            if bool(mcp_tool_names) == bool(mcp_tool_ids):
                return _SELECT_ID
            existing = {link.mcp_tool_id for link in agent.mcp_tool_links}
            selected = set(mcp_tool_ids or ())
            lower_names = {n.lower() for n in mcp_tool_names or ()}
            condition = (
                McpTool.id.in_(selected) if selected else func.lower(McpTool.name).in_(lower_names)
            )
            result = await session.execute(
                select(McpTool)
                .join(McpServer, McpServer.id == McpTool.server_id)
                .where(
                    private_scope_predicate(McpServer, ctx.org_context),
                    condition,
                )
            )
            found = await keep_linkable(ctx.org_context, "mcp_tool", result.scalars().all())
            if selected:
                if {t.id for t in found} != selected:
                    return _SELECT_ID
            elif _ambiguous([t.name for t in found]):
                return _SELECT_ID
            if not found:
                return "도구를 찾을 수 없습니다."
            found = [t for t in found if t.id not in existing]
            if not found:
                return "모든 도구가 이미 추가되어 있습니다."
            for mt in found:
                agent.mcp_tool_links.append(AgentMcpToolLink(mcp_tool_id=mt.id))
            ids = [mt.id for mt in found]
            if refused := await commit_links(session, ctx.org_context, agent.id, mcp_tool_ids=ids):
                return refused

            added = [mt.name for mt in found]
            return f"MCP 도구 추가 완료: {', '.join(added)}"

    async def remove_mcp_tool_from_agent(
        mcp_tool_names: list[str] | None = None, mcp_tool_ids: list[UUID] | None = None
    ) -> str:
        """에이전트에서 MCP 도구를 제거합니다 (배치 지원).

        Args:
            mcp_tool_names: 제거할 MCP 도구 이름 목록.
        """
        async with ctx.session_factory() as session:
            agent = await get_agent_with_session(ctx, session)
            if not agent:
                return "에이전트를 찾을 수 없습니다."

            if bool(mcp_tool_names) == bool(mcp_tool_ids):
                return _SELECT_ID
            selected = set(mcp_tool_ids or ())
            lower_names = {n.lower() for n in mcp_tool_names or ()}
            targets = [
                link
                for link in agent.mcp_tool_links
                if link.mcp_tool
                and (link.mcp_tool_id in selected or link.mcp_tool.name.lower() in lower_names)
            ]
            removed = [link.mcp_tool.name for link in targets]
            if (selected and {link.mcp_tool_id for link in targets} != selected) or (
                not selected and _ambiguous(removed)
            ):
                return _SELECT_ID
            if not targets:
                return "해당 도구가 에이전트에 없습니다."
            for link in targets:
                await session.delete(link)
            await commit_relinked(session, ctx.org_context, agent.id)
            return f"MCP 도구 제거 완료: {', '.join(removed)}"

    return [
        StructuredTool.from_function(
            coroutine=add_tool_to_agent,
            name="add_tool_to_agent",
            description="에이전트에 도구 배치 추가. 목록에 나온 ID를 사용하세요.",
        ),
        StructuredTool.from_function(
            coroutine=remove_tool_from_agent,
            name="remove_tool_from_agent",
            description="에이전트에서 도구 배치 제거. 목록에 나온 ID를 사용하세요.",
        ),
        StructuredTool.from_function(
            coroutine=add_mcp_tool_to_agent,
            name="add_mcp_tool_to_agent",
            description="에이전트에 MCP 도구 배치 추가. 목록에 나온 ID를 사용하세요.",
        ),
        StructuredTool.from_function(
            coroutine=remove_mcp_tool_from_agent,
            name="remove_mcp_tool_from_agent",
            description="에이전트에서 MCP 도구 배치 제거. 목록에 나온 ID를 사용하세요.",
        ),
    ]
