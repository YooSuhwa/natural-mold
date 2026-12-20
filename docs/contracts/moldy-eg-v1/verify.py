"""Check the shared wire examples offline. No server policy is run here."""

import json
import sys
from pathlib import Path
from uuid import UUID


def validate(row, cases):
    state, kind, req = row["initial"], row["kind"], row["request"]
    expected = row["expected"]
    status = expected["http"]
    assert status in {200, 404, 409, 422, 503}
    assert expected["delta"] == {
        "stored": int(status == 200 and not state.get("prior")),
        "applied": 0,
        "canceled": int(
            status == 200
            and kind == "promote"
            and state.get("predecessor", True) is not None
        ),
        "cost": 0,
    }
    if not state["owner"] or not state.get("enabled", True):
        assert status == 404
    if state["policy"] in ("block", "unavailable"):
        assert status == (422 if state["policy"] == "block" else 503)
    if status != 200:
        assert set(expected) == {"http", "delta"}
    ag = kind in {"send", "retry", "steer"}
    body = req["forwardedProps"]["moldy"] if ag else req
    if ag:
        assert row["path"] == f"/api/conversations/{req['threadId']}/ag-ui/runs"
        assert req["threadId"] == state["execution_conversation_id"]
        assert body["operation"] == kind
    if status == 422:
        if state["policy"] == "allow":
            invalid = {
                "missing-main": "main" not in body,
                "mixed-card": {"change_text", "input_ref"} <= body.keys(),
                "edit-mixed": "unknown" in body,
                "both-targets": {"expected_predecessor_run_id", "target_run_id"}
                <= body.keys(),
                "retry-text": bool(req.get("messages")),
            }
            assert invalid[row["id"]]
        return
    if row["id"] == "stale-generation":
        assert (
            status == 409
            and body["main"]["main_generation"] < state["main"]["main_generation"]
        )
    if row["id"] == "changed-predecessor":
        assert (
            status == 409
            and body["expected_predecessor_run_id"] != state["predecessor"]
        )
    if row["id"] == "same-mask-conflict":
        prior = cases[state["prior"]]
        assert prior["expected"]["display"] == state["mask_result"] and status == 409
        assert prior["request"]["action_id"] == body["action_id"]
        assert (
            prior["request"]["input"]["messages"][0]["content"]
            != body["input"]["messages"][0]["content"]
        )
    if status != 409:
        assert body.get("main") == state["main"]
    if "main" in body:
        main = body["main"]
        assert set(main) == {
            "main_conversation_id",
            "main_generation",
            "context_revision",
            "checkpoint_id",
        }
        UUID(main["main_conversation_id"])
        assert type(main["main_generation"]) is type(main["context_revision"]) is int
        assert main["checkpoint_id"] is None or isinstance(main["checkpoint_id"], str)
    if kind == "steer":
        assert req["runId"] == "mctl1:steer:" + body["requestId"]
        assert (
            body["targetRunId"] == state["target_run_id"]
            and not body["queueIfCompleted"]
        )
        assert body["text"] and not req["messages"]
        if status == 200:
            assert expected["sse"]["name"] == "moldy.command_receipt"
            value = expected["sse"]["value"]
            receipt = value["receipt"]
            assert receipt["id"] == value["receiptId"]
            assert receipt["run_id"] == body["targetRunId"]
            assert receipt["conversation_id"] == req["threadId"]
            assert receipt["status"] == value["status"] == "pending"
            assert (
                receipt["client_request_id"] == value["requestId"] == body["requestId"]
            )
            assert receipt["text"] == body["text"] and receipt["applied_at"] is None
    elif kind == "retry":
        assert not req["messages"] and set(body) == {
            "operation",
            "main",
            "retryInputId",
        }
        UUID(body["retryInputId"])
    elif not ag:
        if state["main"]:
            UUID(body["action_id"])
        else:
            assert "action_id" not in body and "expected_predecessor_run_id" not in body
        if kind == "work_update":
            assert ("change_text" in body) != ("input_ref" in body)
            UUID(body["step_id"])
            assert body["expected_revision"] == state["work_revision"]
        elif status == 200:
            if state.get("prior"):
                prior = cases[state["prior"]]
                assert req == prior["request"]
                assert (
                    state["queue_revision"]
                    == prior["expected"]["revision"]
                    == expected["revision"]
                )
                assert expected["delta"]["stored"] == 0
            else:
                assert body["expected_revision"] == state["queue_revision"]
            if kind == "queue_edit":
                (message,) = body["input"]["messages"]
                assert message["role"] == "user" and row["path"].endswith(
                    "/" + message["id"]
                )
                assert expected["revision"] == body["expected_revision"] + 1
            elif not state["main"]:
                assert set(body) == (
                    {"expected_revision", "target_run_id"}
                    if kind == "apply"
                    else {"expected_revision"}
                )
            else:
                field = (
                    "target_run_id"
                    if kind == "apply"
                    else "expected_predecessor_run_id"
                )
                assert set(body) == {"action_id", "main", "expected_revision", field}
                assert body[field] == state.get("predecessor", state["target_run_id"])


if __name__ == "__main__":
    rows = json.loads(Path(__file__).with_name("cases.json").read_text())
    assert len(rows) == len({r["id"] for r in rows})
    cases = {row["id"]: row for row in rows}
    assert {
        "legacy-steer",
        "legacy-edit",
        "legacy-apply",
        "legacy-promote",
        "edit-replay",
        "same-mask-conflict",
        "stale-generation",
        "changed-predecessor",
    } <= cases.keys()
    for row in rows:
        validate(row, cases)
    for kind in (
        "send",
        "retry",
        "steer",
        "work_update",
        "queue_edit",
        "apply",
        "promote",
    ):
        assert {200, 422} <= {r["expected"]["http"] for r in rows if r["kind"] == kind}
    if len(sys.argv) > 1:
        dashboard = json.loads(Path(sys.argv[1]).read_text())
        assert dashboard["shared_examples"] == "docs/contracts/moldy-eg-v1/"
        assert dashboard["projection_example"]["operation"] == "GET"
        assert {"A38", "A39", "G01", "G02", "G03"} <= set(dashboard["handoff"]["M5"])
    print(f"{len(rows)} wire examples passed")
