"""Summarize the pinned 1:1 comparison matrix without publishing private runtime state."""

from __future__ import annotations

import argparse
import json
import math
from collections import Counter
from collections.abc import Callable, Iterable
from functools import partial
from pathlib import Path

POLICIES = ("off", "enforce")
READERS = (0, 10, 50, 100)
ARRIVALS = ("staggered", "simultaneous")
ROUNDS = (1, 2, 3)
PHASES = ("open", "idle", "events")
SECONDS = 10
SOLO_TURNS = 20
LATENCIES = (
    "server_admission_wait_ms",
    "headers_ms",
    "first_frame_ms",
    "commit_to_client_apply_ms",
)
TURN_TIMINGS = (
    "create_conversation_ms",
    "submit_to_headers_ms",
    "submit_to_first_text_ms",
    "submit_to_terminal_ms",
    "update_title_ms",
)
SETUP = {
    "source_commit": "9a70206e5ae23989c13c7a35b96be690ff9b6245",
    "data_source": "Room baseline row protocol; verify checkout and RLS against stack-proof.json",
    "replicas": 1,
    "database": "PostgreSQL 16, RLS enabled with non-bypass runtime role",
    "main_pool": {"size": 10, "overflow": 20, "timeout_seconds": 30},
    "protection": ["off", "enforce (company common detector, redact, prohibit original)"],
    "workload": "One private conversation owner with multiple simultaneous HTTP read streams",
    "test_only_http_admission": {
        "opening_through_first_frame": 4,
        "total_including_opening": 100,
        "max_wait_seconds": 4,
    },
    "arrival_spacing_ms": {"staggered": 120, "simultaneous": 0},
    "connection_sampling_ms": 250,
    "phase_seconds": SECONDS,
    "journal_markers_per_second": 1,
    "delivery": "pg_xact_commit_timestamp (UTC) to decoded client event on the same loopback host",
    "host_contention": "Other unit tests ran during early rounds; policy costs cannot be isolated",
    "historical_reference": "rooms-fact-check-20261202.md, AG-UI 단일 실행 부하 측정 (pre-#420)",
    "rooms_queue_bytes": None,
}


def largest(
    rows: list[dict], value: Callable[[dict], float | None]
) -> dict[str, int | float] | None:
    """Each metric keeps its own worst observed round; a tie keeps the earliest round."""
    points = [(v, -row["repetition"]) for row in rows if (v := value(row)) is not None]
    if not points:
        return None
    measurement, negative_round = max(points)
    return {"value": round(measurement, 3), "round": -negative_round}


def p95(samples: list[float]) -> float | None:
    return sorted(samples)[math.ceil(len(samples) * 0.95) - 1] if samples else None


def counts(rows: Iterable[dict]) -> dict[str, int]:
    combined = Counter()
    for row in rows:
        combined.update(row)
    return dict(sorted(combined.items()))


def load_row(path: Path, check: Callable[[dict], dict], issues: dict) -> dict | None:
    if not path.is_file():
        issues["missing"].append(path.stem)
        return None
    try:
        return check(json.loads(path.read_text()))
    except (TypeError, KeyError, ValueError, IndexError, ArithmeticError) as error:
        # Public evidence contains protocol names only; parsing exceptions can carry field values.
        issues["invalid"].append({"row": path.stem, "reason": type(error).__name__})
        return None


def check_stream(row: dict, policy: str, n: int, arrival: str, rep: int) -> dict:
    if (row["policy"], row["readers"], row["admission"], row["repetition"]) != (
        policy,
        n,
        arrival,
        rep,
    ) or set(row["phase_metrics"]) != set(PHASES):
        raise ValueError("inconsistent measurement dimensions")
    if row["seconds_per_phase"] != SECONDS or row["max_opening_handshakes"] != 4:
        raise ValueError("different sampling protocol")
    http = row["http"]
    # Copy status codes from this controlled vocabulary only.
    if any(
        code != "no_headers" and not (code.isascii() and code.isdigit() and len(code) == 3)
        for code in http
    ):
        raise ValueError("invalid HTTP status")
    started = row["readers_started"]
    intentional = row["intentional_503"]
    applied = row["commit_to_client_apply_ms"]["n"]
    rejected = sum(row["admission_decisions"].get(key, 0) for key in ("full", "deadline"))
    faults = {
        "request_count_mismatch": sum(http.values()) != n,
        "admission_mismatch": intentional != rejected or intentional > http.get("503", 0),
        "unexpected_http": sum(http.values()) - http.get("200", 0) - intentional,
        "reader_errors": sum(row["reader_errors"].values()),
        "unsampled_success": started != http.get("200", 0) or row["first_frame_ms"]["n"] != started,
        "header_sample_mismatch": row["headers_ms"]["n"] != n - http.get("no_headers", 0),
        "output_policy_mismatch": row["policy_header_matching_200"] != http.get("200", 0),
        "no_admitted_readers": n > 0 and started == 0,
        "write_count_mismatch": row["writes"] != SECONDS,
        "delivery_incomplete": row["readers_with_all_writes"] != started
        or row["missing_marker_deliveries"] != 0
        or applied != started * row["writes"],
        "pool_timeouts": sum(
            p["pool_queue"]["queue_timeouts"] for p in row["phase_metrics"].values()
        ),
    }
    for metric in LATENCIES:
        sample = row[metric]
        if (sample["n"] > 0) != (sample["p95"] is not None):
            raise ValueError("inconsistent quantile and sample size")
    # Read each used sampler field here so a damaged input is isolated to its row.
    for phase in row["phase_metrics"].values():
        if phase["seconds"] <= 0 or phase["connections"]["poll_interval_ms"] != 250:
            raise ValueError("invalid phase interval")
        for key in ("sql_calls", "select_calls", "api_cpu_percent", "pg_cpu_percent"):
            if not math.isfinite(phase[key]):
                raise ValueError("non-finite phase measurement")
        for key in ("peak_open", "peak_active"):
            _ = phase["connections"][key]
        for key in ("p95_ms", "blocked_p95_ms", "max_ms", "blocked", "retrievals"):
            _ = phase["pool_queue"][key]
    return {**row, "faults": {key: value for key, value in faults.items() if value}}


def phase_stats(rows: list[dict], name: str) -> dict:
    phases = [
        dict(
            row["phase_metrics"][name],
            repetition=row["repetition"],
            readers_started=row["readers_started"],
        )
        for row in rows
    ]
    return {
        "sql_calls_sum": sum(p["sql_calls"] for p in phases),
        "select_calls_sum": sum(p["select_calls"] for p in phases),
        "seconds_sum": round(sum(p["seconds"] for p in phases), 3),
        "worst_select_per_second": largest(phases, lambda p: p["select_calls"] / p["seconds"]),
        "worst_select_per_connected_reader_second": largest(
            phases,
            lambda p: (
                p["select_calls"] / p["seconds"] / p["readers_started"]
                if p["readers_started"] and name != "open"
                else None
            ),
        ),
        "worst_api_cpu_percent": largest(phases, lambda p: p["api_cpu_percent"]),
        "worst_pg_cpu_percent": largest(phases, lambda p: p["pg_cpu_percent"]),
        "worst_pool_wait_p95_ms": largest(phases, lambda p: p["pool_queue"]["p95_ms"]),
        "worst_blocked_pool_wait_p95_ms": largest(
            phases, lambda p: p["pool_queue"]["blocked_p95_ms"]
        ),
        "worst_pool_wait_max_ms": largest(phases, lambda p: p["pool_queue"]["max_ms"]),
        "pool_retrievals": sum(p["pool_queue"]["retrievals"] for p in phases),
        "blocked_pool_retrievals": sum(p["pool_queue"]["blocked"] for p in phases),
        "pool_timeouts": sum(p["pool_queue"]["queue_timeouts"] for p in phases),
        "peak_connections": largest(phases, lambda p: p["connections"]["peak_open"]),
        "peak_active_connections": largest(phases, lambda p: p["connections"]["peak_active"]),
    }


def summarize_streams(rows: list[dict], policy: str, n: int, arrival: str) -> dict:
    http = counts(row["http"] for row in rows)
    requested = len(rows) * n
    intended = sum(row["intentional_503"] for row in rows)
    return {
        "policy": policy,
        "readers": n,
        "admission": arrival,
        "rounds": [r["repetition"] for r in rows],
        "requested": requested,
        "admitted": sum(r["readers_started"] for r in rows),
        "received_all": sum(r["readers_with_all_writes"] for r in rows),
        "delivered_markers": sum(r["commit_to_client_apply_ms"]["n"] for r in rows),
        "missing_deliveries": sum(r["missing_marker_deliveries"] for r in rows),
        "http": http,
        "intentional_503": intended,
        "unexpected_http": sum(http.values()) - http.get("200", 0) - intended,
        "reader_errors": sum(sum(r["reader_errors"].values()) for r in rows),
        "worst_p95_ms": {key: largest(rows, lambda r, k=key: r[k]["p95"]) for key in LATENCIES},
        "phases": {phase: phase_stats(rows, phase) for phase in PHASES},
    }


def check_solo(row: dict, policy: str, rep: int) -> dict:
    if row["policy"] != policy:
        raise ValueError("solo policy mismatch")
    samples = row["samples"]
    success = [sample["timings"] for sample in samples if "timings" in sample]
    if row["failures"] != len(samples) - len(success):
        raise ValueError("solo outcome mismatch")
    return {
        "repetition": rep,
        "turns": len(samples),
        "successes": len(success),
        "p95_ms": {k: p95([t[k] for t in success]) for k in TURN_TIMINGS},
        "faults": len(samples) != SOLO_TURNS or len(success) != SOLO_TURNS,
    }


def aggregate(directory: Path) -> dict:
    if not directory.is_dir():
        raise ValueError("The row directory must exist")
    issues: dict[str, list] = {"missing": [], "invalid": [], "failed": []}
    streams, solos = [], []
    for policy in POLICIES:
        solo = []
        for rep in ROUNDS:
            path = directory / f"{policy}-solo-{rep}.json"
            row = load_row(path, partial(check_solo, policy=policy, rep=rep), issues)
            if row:
                solo.append(row)
                if row["faults"]:
                    issues["failed"].append({"row": path.stem, "reason": "incomplete solo turns"})
        solos.append(
            {
                "policy": policy,
                "rounds": solo,
                "worst_p95_ms": {
                    key: largest(solo, lambda r, k=key: r["p95_ms"][k]) for key in TURN_TIMINGS
                },
            }
        )
        for n in READERS:
            for arrival in ARRIVALS:
                group = []
                for rep in ROUNDS:
                    path = directory / f"{policy}-{n}-{arrival}-{rep}.json"

                    checked = partial(check_stream, policy=policy, n=n, arrival=arrival, rep=rep)
                    row = load_row(path, checked, issues)
                    if row:
                        group.append(row)
                        if row["faults"]:
                            issues["failed"].append({"row": path.stem, "faults": row["faults"]})
                if group:
                    streams.append(summarize_streams(group, policy, n, arrival))
    return {
        "protocol": SETUP,
        "coverage": {
            "status": "failed"
            if issues["failed"] or issues["invalid"]
            else "incomplete"
            if issues["missing"]
            else "complete",
            "expected_stream_rows": 48,
            "observed_stream_rows": sum(len(g["rounds"]) for g in streams),
            "expected_solo_rows": 6,
            "observed_solo_rows": sum(len(s["rounds"]) for s in solos),
            **issues,
        },
        "totals": {
            key: sum(g[key] for g in streams)
            for key in (
                "requested",
                "admitted",
                "received_all",
                "delivered_markers",
                "missing_deliveries",
                "intentional_503",
                "unexpected_http",
                "reader_errors",
            )
        },
        "http": counts(g["http"] for g in streams),
        "streams": streams,
        "solo": solos,
    }


def worst(point: dict | None) -> str:
    return f"{point['value']:,.2f} ({point['round']})" if point else "—"


def markdown(result: dict) -> str:
    coverage, totals = result["coverage"], result["totals"]
    rows = [
        "# Rooms 3-0 · 기존 1:1 웹 채팅 기준선",
        "",
        f"측정 상태 **{coverage['status']}**. 구독 {coverage['observed_stream_rows']}/48회, "
        f"단독 채팅 {coverage['observed_solo_rows']}/6회. HTTP 요청 {totals['requested']:,}건 중 "
        f"{totals['admitted']:,}건에서 구독이 시작됐고 "
        f"{totals['received_all']:,}건이 모든 쓰기를 수신했습니다. "
        f"접수 제한 503은 {totals['intentional_503']:,}건, 그 밖의 HTTP 오류·헤더 미수신은 "
        f"{totals['unexpected_http']:,}건, 독자 오류는 {totals['reader_errors']:,}건입니다.",
        "",
        "기준 소스는 `9a70206e5`입니다. 격리 PostgreSQL 16과 RLS를 사용하고 API 복제본은 1개, "
        "기본 풀은 10+20, 풀 대기는 최대 30초입니다. "
        "보호를 켠 조건은 회사 정책의 공통 탐지기와 원문 마스킹을 사용합니다.",
        "",
        "대화 소유자 한 명의 여러 탭을 HTTP 독자로 재현합니다. "
        "순차 접속 간격은 120ms이고 일제 접속은 지연이 없습니다. "
        "측정 전용 API 래퍼가 첫 프레임까지 동시 접수 4건, "
        "접수 중인 요청을 포함해 총 100건, 대기 4초를 허용합니다. "
        "초기 회차는 같은 호스트에서 다른 단위 테스트와 함께 실행했습니다. "
        "정책 간 수치 차이에는 호스트 자원 경합이 포함될 수 있습니다.",
        "",
        "기획 첨부 `rooms-fact-check-20261202.md`의 ‘AG-UI 단일 실행 부하 측정’은 "
        "#420 이전의 기록입니다. "
        "당시 접수 제한 없이 50개를 동시에 열었을 때 일부 요청에서 30초 뒤 HTTP 500이 발생했고, "
        "100개 순차 접속의 유휴 약 10초 동안 SELECT 15,918회를 기록했습니다. "
        "실제 Rooms 사용자·복제본의 전달 및 재접속은 후속 S10·S11 시험 범위입니다.",
        "",
        "## 구독 결과",
        "",
        "각 지연은 회차별 p95의 최댓값(ms)이며 괄호는 회차입니다. "
        "헤더에는 거부 응답이 포함됩니다. 첫 프레임은 프레임을 받은 요청에서 집계합니다. "
        "커밋→적용은 저널 쓰기 트랜잭션의 `pg_xact_commit_timestamp`부터 같은 호스트의 "
        "HTTP 클라이언트가 개별 이벤트를 디코딩해 메모리에 적용한 UTC 시각까지입니다. "
        "브라우저 페인트와 기존 1:1 경로에 없는 Rooms 큐 바이트는 계측 범위 밖입니다.",
        "",
        "| 보호 | 독자 | 접속 | 회차 | 시작/요청 | 전량 수신 | 의도 503 "
        "| 기타 HTTP/독자 오류 | 헤더 | 첫 프레임 | 커밋→적용 |",
        "|---|---:|---|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for g in result["streams"]:
        p = g["worst_p95_ms"]
        rounds = ",".join(map(str, g["rounds"]))
        rows.append(
            f"| {g['policy']} | {g['readers']} | {g['admission']} | {rounds} "
            f"| {g['admitted']}/{g['requested']} | {g['received_all']} | {g['intentional_503']} "
            f"| {g['unexpected_http']}/{g['reader_errors']} | {worst(p['headers_ms'])} "
            f"| {worst(p['first_frame_ms'])} | {worst(p['commit_to_client_apply_ms'])} |"
        )
    rows.extend(
        [
            "",
            "## 단독 웹 채팅과 쓰기",
            "",
            "각 정책에서 회차당 20턴을 직렬 실행합니다. "
            "표는 정확한 답변·완료·정책 적용·제목 저장을 확인한 턴의 회차별 p95(ms)입니다. "
            "대화 생성과 제목 저장은 HTTP 응답을 받은 시점을 사용합니다.",
            "",
            "| 보호 | 회차 | 성공/실행 | 대화 생성 | 전송→헤더 "
            "| 전송→첫 본문 | 전송→완료 | 제목 저장 |",
            "|---|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for s in result["solo"]:
        for r in s["rounds"]:
            vals = " | ".join(
                "—" if (v := r["p95_ms"][k]) is None else f"{v:,.2f}" for k in TURN_TIMINGS
            )
            rows.append(
                f"| {s['policy']} | {r['repetition']} | {r['successes']}/{r['turns']} | {vals} |"
            )
    rows.extend(
        [
            "",
            "## 구간별 DB·API 부하",
            "",
            "SQL·SELECT는 관측 회차의 누계입니다. CPU는 코어 하나를 100%로 한 구간 평균 중 최댓값, "
            "풀 대기는 전체 커넥션 획득의 회차별 p95 중 최댓값(ms)입니다. "
            "최대 활성 연결은 250ms 간격 표본입니다. "
            "유휴와 쓰기는 각각 10초이며 쓰기 구간에는 초당 마커 하나를 커밋합니다. "
            "마지막 수신을 기다리는 시간은 SQL·CPU 구간 밖입니다.",
            "",
            "| 보호 | 독자 | 접속 | 구간 | SQL/SELECT 합계 | API CPU % "
            "| PG CPU % | 풀 대기 p95 | 풀 만료 | 최대 활성 연결 |",
            "|---|---:|---|---|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for g in result["streams"]:
        for name, phase in g["phases"].items():
            rows.append(
                f"| {g['policy']} | {g['readers']} | {g['admission']} | {name} "
                f"| {phase['sql_calls_sum']:,}/{phase['select_calls_sum']:,} "
                f"| {worst(phase['worst_api_cpu_percent'])} "
                f"| {worst(phase['worst_pg_cpu_percent'])} "
                f"| {worst(phase['worst_pool_wait_p95_ms'])} "
                f"| {phase['pool_timeouts']} | {worst(phase['peak_active_connections'])} |"
            )
    if coverage["missing"] or coverage["invalid"] or coverage["failed"]:
        rows.extend(["", "## 누락·오류", ""])
        for group in ("missing", "invalid", "failed"):
            items = [i if isinstance(i, str) else i["row"] for i in coverage[group]]
            if items:
                rows.append(f"- {group} ({len(items)}건) " + ", ".join(items))
    return "\n".join(rows) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("rowdir", type=Path)
    parser.add_argument("outputdir", type=Path)
    args = parser.parse_args()
    report = aggregate(args.rowdir)
    public = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    args.outputdir.mkdir(parents=True, exist_ok=True)
    (args.outputdir / "report.json").write_text(public)
    (args.outputdir / "baseline.md").write_text(markdown(report))


if __name__ == "__main__":
    main()
