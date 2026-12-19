"""Check the shared wire examples offline. No server policy is run here."""

import json
import sys
from pathlib import Path
from uuid import UUID


def require(condition):
    if not condition:
        raise AssertionError("Wire contract mismatch")


def validate(row, cases):
    state, kind, req = (row["initial"], row["kind"], row["request"])
    expected = row["expected"]
    status = expected["http"]
    require(status in {200, 404, 409, 422, 503})
    require(
        expected["delta"]
        == {
            "stored": int(status == 200 and (not state.get("prior"))),
            "applied": 0,
            "canceled": int(
                status == 200 and kind == "promote" and (state.get("predecessor", True) is not None)
            ),
            "cost": 0,
        }
    )
    if not state["owner"] or not state.get("enabled", True):
        require(status == 404)
    if state["policy"] in ("block", "unavailable"):
        require(status == (422 if state["policy"] == "block" else 503))
    if status != 200:
        require(set(expected) == {"http", "delta"})
    ag = kind in {"send", "retry", "steer"}
    body = req["forwardedProps"]["moldy"] if ag else req
    if ag:
        require(row["path"] == f"/api/conversations/{req['threadId']}/ag-ui/runs")
        require(req["threadId"] == state["execution_conversation_id"])
        require(body["operation"] == kind)
    if status == 422:
        if state["policy"] == "allow":
            invalid = {
                "missing-main": "main" not in body,
                "mixed-card": {"change_text", "input_ref"} <= body.keys(),
                "edit-mixed": "unknown" in body,
                "both-targets": {"expected_predecessor_run_id", "target_run_id"} <= body.keys(),
                "retry-text": bool(req.get("messages")),
            }
            require(invalid[row["id"]])
        return
    if row["id"] == "stale-generation":
        require(
            status == 409 and body["main"]["main_generation"] < state["main"]["main_generation"]
        )
    if row["id"] == "changed-predecessor":
        require(status == 409 and body["expected_predecessor_run_id"] != state["predecessor"])
    if row["id"] == "same-mask-conflict":
        prior = cases[state["prior"]]
        require(prior["expected"]["display"] == state["mask_result"] and status == 409)
        require(prior["request"]["action_id"] == body["action_id"])
        require(
            prior["request"]["input"]["messages"][0]["content"]
            != body["input"]["messages"][0]["content"]
        )
    if status != 409:
        require(body.get("main") == state["main"])
    if "main" in body:
        main = body["main"]
        require(
            set(main)
            == {"main_conversation_id", "main_generation", "context_revision", "checkpoint_id"}
        )
        UUID(main["main_conversation_id"])
        require(type(main["main_generation"]) is type(main["context_revision"]) is int)
        require(main["checkpoint_id"] is None or isinstance(main["checkpoint_id"], str))
    if kind == "steer":
        require(req["runId"] == "mctl1:steer:" + body["requestId"])
        require(body["targetRunId"] == state["target_run_id"] and (not body["queueIfCompleted"]))
        require(body["text"] and (not req["messages"]))
        if status == 200:
            require(expected["sse"]["name"] == "moldy.command_receipt")
            value = expected["sse"]["value"]
            receipt = value["receipt"]
            require(receipt["id"] == value["receiptId"])
            require(receipt["run_id"] == body["targetRunId"])
            require(receipt["conversation_id"] == req["threadId"])
            require(receipt["status"] == value["status"] == "pending")
            require(receipt["client_request_id"] == value["requestId"] == body["requestId"])
            require(receipt["text"] == body["text"] and receipt["applied_at"] is None)
    elif kind == "retry":
        require(not req["messages"] and set(body) == {"operation", "main", "retryInputId"})
        UUID(body["retryInputId"])
    elif not ag:
        if state["main"]:
            UUID(body["action_id"])
        else:
            require("action_id" not in body and "expected_predecessor_run_id" not in body)
        if kind == "work_update":
            require(("change_text" in body) != ("input_ref" in body))
            UUID(body["step_id"])
            require(body["expected_revision"] == state["work_revision"])
        elif status == 200:
            if state.get("prior"):
                prior = cases[state["prior"]]
                require(req == prior["request"])
                require(
                    state["queue_revision"] == prior["expected"]["revision"] == expected["revision"]
                )
                require(expected["delta"]["stored"] == 0)
            else:
                require(body["expected_revision"] == state["queue_revision"])
            if kind == "queue_edit":
                (message,) = body["input"]["messages"]
                require(message["role"] == "user" and row["path"].endswith("/" + message["id"]))
                require(expected["revision"] == body["expected_revision"] + 1)
            elif not state["main"]:
                require(
                    set(body)
                    == (
                        {"expected_revision", "target_run_id"}
                        if kind == "apply"
                        else {"expected_revision"}
                    )
                )
            else:
                field = "target_run_id" if kind == "apply" else "expected_predecessor_run_id"
                require(set(body) == {"action_id", "main", "expected_revision", field})
                require(body[field] == state.get("predecessor", state["target_run_id"]))


if __name__ == "__main__":
    rows = json.loads(Path(__file__).with_name("cases.json").read_text())
    require(len(rows) == len({r["id"] for r in rows}))
    cases = {row["id"]: row for row in rows}
    require(
        {
            "legacy-steer",
            "legacy-edit",
            "legacy-apply",
            "legacy-promote",
            "edit-replay",
            "same-mask-conflict",
            "stale-generation",
            "changed-predecessor",
        }
        <= cases.keys()
    )
    for row in rows:
        try:
            validate(row, cases)
        except AssertionError as error:
            raise AssertionError(row["id"]) from error
    for kind in ("send", "retry", "steer", "work_update", "queue_edit", "apply", "promote"):
        require({200, 422} <= {r["expected"]["http"] for r in rows if r["kind"] == kind})
    if len(sys.argv) > 1:
        dashboard = json.loads(Path(sys.argv[1]).read_text())
        require(dashboard["shared_examples"] == "docs/contracts/moldy-eg-v1/")
        require(dashboard["projection_example"]["operation"] == "GET")
        require({"A38", "A39", "G01", "G02", "G03"} <= set(dashboard["handoff"]["M5"]))
    print(f"{len(rows)} wire examples passed")
