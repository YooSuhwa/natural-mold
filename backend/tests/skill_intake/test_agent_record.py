import pytest

from app.skills.intake.agent_record import AgentRecord


def test_atif_links_out_of_order_results_and_scopes_reused_ids_to_the_model_step():
    record = AgentRecord("trial", "sales", "표를 만들어 줘")
    read = {"id": "c1", "name": "read_file", "args": {"file_path": "/skills/sales/SKILL.md"}}
    run = {
        "id": "c2",
        "name": "execute_in_skill",
        "args": {"argv": ["node", "scripts/report.cjs", "12 월"]},
    }
    step = record.add_step("", [read, run])
    run["args"]["argv"].append("--late-mutation")
    record.add_result(step, 1, "c2", "saved")
    record.add_result(step, 0, "c1", "보고서 작성 안내")
    again = record.add_step("", [read])
    record.add_result(again, 0, "c1", "열기 실패", is_error=True)
    record.add_step("완료했어요.")

    assert record.record["schema_version"] == "ATIF-v1.2"
    assert record.record["session_id"] == "trial"
    user, tools, retry, answer = record.record["steps"]
    assert user == {"step_id": 1, "source": "user", "message": "표를 만들어 줘"}
    assert tools["step_id"] == 2
    assert tools["tool_calls"][0]["arguments"]["file_path"] == "/workspace/skills/sales/SKILL.md"
    assert tools["tool_calls"][1]["function_name"] == "execute"
    assert tools["tool_calls"][1]["arguments"]["command"] == (
        "cd /workspace/skills/sales && node scripts/report.cjs '12 월'"
    )
    assert [result["content"] for result in tools["observation"]["results"]] == [
        "보고서 작성 안내",
        "saved",
    ]
    assert retry["observation"]["results"][0]["extra"]["tool_result_is_error"] is True
    assert answer["message"] == "완료했어요."
    assert record.invalid_results is False


@pytest.mark.parametrize("key", [(1, 0, "a"), (2, 1, "a"), (2, 0, "b"), (2, 0, "a")])
def test_wrong_or_duplicate_result_cannot_replace_the_observed_value(key: tuple[int, int, str]):
    record = AgentRecord("trial", "sales", "안내")
    step = record.add_step("", [{"id": "a", "name": "ls", "args": {"path": "/skills/sales"}}])
    record.add_result(step, 0, "a", "first")
    record.add_result(*key, "second")
    assert record.invalid_results is True
    assert record.record["steps"][1]["observation"]["results"][0]["content"] == "first"


@pytest.mark.parametrize("name", ["grep", "read_file", "write_file", "edit_file"])
def test_storage_drops_file_bodies_but_retains_the_record_needed_for_scoring(name):
    record = AgentRecord("trial", "sales", {"input": "요약"})
    args = {"file_path": "/outputs/out.txt"}
    if name in {"write_file", "edit_file"}:
        args["content"] = "file-body"
    step = record.add_step("", [{"id": "a", "name": name, "args": args}])
    record.add_result(step, 0, "a", "file-body")
    detail = str(record.for_storage())
    assert "file-body" not in detail
    assert "/outputs/out.txt" in detail
    assert "file-body" in str(record.record)
