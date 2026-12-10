"""An independent job's child runs in a hidden conversation nobody types into (C1 scope 10)."""

from pathlib import Path
from uuid import uuid4

import pytest

from app.agent_runtime.lease_model_factory import LeaseModelSpec
from app.agent_runtime.prepared_run_input_builder import (
    PreparedRunSources,
    build_preparation_inputs,
)
from app.agent_runtime.runtime_config import AgentConfig
from app.agent_runtime.runtime_preparation_bindings import _runtime_preparation_bindings
from tests.authz.unit_scope_fixture import unit_context


@pytest.mark.parametrize("independent_job", [False, True])
def test_an_independent_job_cannot_wait_for_a_user_answer(
    tmp_path: Path, independent_job: bool
) -> None:
    model = LeaseModelSpec(provider="openai", model_name="synthetic", api_key="fixture")
    config = AgentConfig(
        provider="openai",
        model_name=model.model_name,
        base_url=None,
        api_key=None,
        org_context=unit_context(uuid4()),
        system_prompt="",
        tools_config=[],
        thread_id=str(uuid4()),
        independent_job=independent_job,
    )
    sources = PreparedRunSources(
        cfg=config,
        model=model,
        messages_history=[],
        data_dir=tmp_path / "data",
        run_root=tmp_path / "run",
    )
    bindings = _runtime_preparation_bindings()

    inputs = build_preparation_inputs(sources, bindings=bindings)

    names = {tool.name for tool in inputs.tools}
    asks = "ask_user" in names
    tells = bindings.interactive_tool_instruction_prompt() in inputs.system_prompt
    waits = "ask_user" in (inputs.interrupt_on or {})
    assert (asks, tells, waits) == ((False,) * 3 if independent_job else (True,) * 3)
