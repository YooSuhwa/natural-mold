from __future__ import annotations

import os
from contextlib import ExitStack, suppress

from e2e_cleanup_contract import preexecution_failure_reason
from e2e_protected_browser import issue_certificates, start_browser
from e2e_runner_cleanup import cleanup_resources
from e2e_runner_cli import run_cli
from e2e_runner_contract import (
    PROTECTED_PORTS,
    PROTECTED_PROXY_PORT,
    E2eContractError,
    E2eDsns,
    FinalE2eRun,
    Lane,
    Project,
    SelfTest,
    lane_ports,
    parse_e2e_dsns,
    portless_ports,
    use_portless,
)
from e2e_runner_environment import assert_pinned_node, build_lane_environment
from e2e_runner_execution import read_execution_receipt
from e2e_runner_export import ExportReceipt, export_artifacts
from e2e_runner_finalization import publish_and_export_artifacts
from e2e_runner_mail import ACCOUNT_MAIL_SPEC, start_test_inbox
from e2e_runner_manifest import build_manifest
from e2e_runner_playwright import (
    PlaywrightOutcome,
    PlaywrightReceiptError,
    assert_exact_selection,
    parse_playwright_execution_json,
)
from e2e_runner_process import (
    OwnedProcessInterrupted,
    assert_ports_available,
    lock_ports,
    run_owned_process,
)
from e2e_runner_proxy import (
    ProxyStartError,
    read_proxy_receipt,
    start_live_proxy,
    stop_live_proxy,
)
from e2e_runner_runtime import (
    E2eResources,
    ProvisioningError,
    provision_resources,
    remove_owned_container,
)
from e2e_runner_scenario import (
    cleanup_passed,
    empty_cleanup,
    ensure_results_directory,
    initial_ownership,
    live_egress_passed,
    playwright_argv,
    prepare_live_contract,
    resource_facts,
    secrets_from_environment,
    selection_environment,
    supports_local_trace,
)
from postgres_manifest_io import (
    RunnerInterrupted,
    defer_cleanup_signals,
    keep_out_of_manifest,
)
from postgres_runner_runtime import OwnedContainer

_RUN_FAILURES = frozenset(
    {
        "playwright_failed",
        "playwright_list_failed",
        "server_start_failed",
        "empty_playwright_selection",
        "signal",
        "child_interrupted",
        "child_start_failed",
        "execution_selection_mismatch",
    }
)


def _run(
    lane: Lane,
    project: Project,
    arguments: tuple[str, ...],
    self_test: SelfTest = "normal",
    final_run: FinalE2eRun | None = None,
) -> tuple[dict[str, object], int]:
    resources: E2eResources | None = None
    proxy = None
    inbox = None
    browser = None
    selected_ids: tuple[str, ...] = ()
    executed_ids: tuple[str, ...] = ()
    skipped_ids: tuple[str, ...] = ()
    diagnostics: tuple[PlaywrightOutcome, ...] = ()
    unexpected_failure_count = 0
    export = ExportReceipt(False, None, (), ())
    cleanup: dict[str, bool | None] = empty_cleanup()
    status, reason, child_exit = "failed", "not_started", 70
    process_stopped = True
    runner_receipts_published = True
    secrets_to_scan: tuple[str, ...] = ()
    egress: dict[str, object] = {"enabled": False, "clean_stop": True, "records": []}
    ownership = initial_ownership()
    run_id = os.urandom(12).hex()
    inherited = dict(os.environ)
    claims = ExitStack()
    failure_before_cleanup = None

    try:
        assert_pinned_node()
        portless = use_portless()
        if not portless:
            ports: tuple[int, ...] = lane_ports(lane)
            if ports == PROTECTED_PORTS:
                ports = (*ports, PROTECTED_PROXY_PORT)
            lock_ports(claims, ports)
            assert_ports_available(ports)
        if lane == "live" and any(
            not inherited.get(name, "").strip()
            for name in ("E2E_LLM_BASE_URL", "E2E_LLM_API_KEY", "E2E_LLM_MODEL")
        ):
            raise RuntimeError("live_llm_configuration_missing")
        resources = provision_resources(lane, project)
        ownership["run_root"] = True
        ownership["database"] = True
        run_id = resources.run_id
        env = build_lane_environment(lane, project, resources.dsns, resources.run_root)
        if portless:
            resources.portless = True
            frontend, backend, port = portless_ports(run_id)
            ports = (frontend, backend, port)
            lock_ports(claims, ports)
            assert_ports_available(ports)
            host = f"e2e-{run_id}.moldy.localhost"
            origin = f"https://{host}:{port}"
            issue_certificates(resources.run_root / "tls", host)
            env.update(
                E2E_FRONTEND_PORT=str(frontend),
                E2E_BACKEND_PORT=str(backend),
                E2E_PORTLESS="1",
                E2E_BASE_URL=origin,
                E2E_API_BASE_URL=origin,
                NODE_EXTRA_CA_CERTS=str(resources.run_root / "tls/ca.crt"),
                COOKIE_SECURE="true",
            )
            print(f"Portless E2E: {origin}", flush=True)
        if env.get("E2E_PROTECTED_HTTPS") == "1":
            assert_ports_available((PROTECTED_PROXY_PORT,))
            browser = OwnedContainer(resources.owner.owner_token, run_id, f"moldy-browser-{run_id}")
            env.update(start_browser(browser, resources.run_root))
        if self_test == "dsn-failure":
            parse_e2e_dsns(
                E2eDsns(
                    resources.dsns.async_url,
                    resources.dsns.sync_url.replace(resources.run_id, "mismatch"),
                    resources.dsns.integration_url,
                ),
                lane,
            )
        if self_test == "server-failure":
            env["MOLDY_BACKEND_SOURCE_ROOT"] = str(resources.run_root / "missing-backend")
        secrets_to_scan = secrets_from_environment(
            env,
            postgres_password=resources.postgres_password,
        )
        runner_dir = resources.run_root / "runner"
        runner_dir.mkdir(mode=0o700)
        expected = prepare_live_contract(lane, project, env)
        list_env = selection_environment(lane, env)
        effective_arguments = (
            ("e2e/__forced_missing__.spec.ts",) if self_test == "spec-failure" else arguments
        )
        list_result = run_owned_process(
            playwright_argv(project, effective_arguments, selection_only=True),
            cwd=resources.run_root / "frontend",
            env=list_env,
            stdout_path=runner_dir / "selection.json",
            stderr_path=runner_dir / "selection.log",
        )
        process_stopped = list_result.process_group_stopped
        if list_result.returncode != 0:
            raise RuntimeError("playwright_list_failed")
        selection = parse_playwright_execution_json(runner_dir / "selection.json")
        selected = selection.nodes
        skipped_ids = tuple(node.node_id for node in selection.skipped_nodes)
        if any(node.project != project for node in selected):
            raise PlaywrightReceiptError("project_selection_mismatch")
        if expected is not None:
            assert_exact_selection(selected, expected)
        selected_ids = tuple(node.node_id for node in selected)
        ensure_results_directory(resources.run_root, project)
        if any(node.spec == ACCOUNT_MAIL_SPEC for node in selected):
            inbox = OwnedContainer(resources.owner.owner_token, run_id, f"moldy-inbox-{run_id}")
            env.update(start_test_inbox(inbox, env["E2E_FRONTEND_PORT"]))
        if portless:
            env["ACCOUNT_PUBLIC_ORIGIN"] = env["E2E_BASE_URL"]
        if self_test == "sigint":
            raise RunnerInterrupted(2)
        if lane == "live":
            proxy = start_live_proxy(resources, inherited)
            ownership["proxy"] = True
            env.update(
                {
                    "E2E_LLM_BASE_URL": proxy.base_url,
                    "E2E_LLM_API_KEY": proxy.token,
                    "E2E_LLM_MODEL": inherited["E2E_LLM_MODEL"],
                }
            )
            secrets_to_scan += (inherited["E2E_LLM_API_KEY"], proxy.token)
        assert_ports_available(ports)
        if (
            not inherited.get("CI")
            and inherited.get("E2E_LOCAL_TRACE") == "1"
            and supports_local_trace(project, effective_arguments)
        ):
            env["E2E_LOCAL_TRACE"] = "1"
        execution = run_owned_process(
            playwright_argv(project, effective_arguments, selection_only=False),
            cwd=resources.run_root / "frontend",
            env={**env, "DEBUG": "pw:webserver"},
            stdout_path=runner_dir / "execution.log",
            stderr_path=runner_dir / "execution.stderr.log",
        )
        if self_test != "server-failure":
            ownership.update({"backend": True, "frontend": True})
        process_stopped = process_stopped and execution.process_group_stopped
        child_exit = execution.returncode
        if execution.returncode != 0:
            reason = "server_start_failed" if self_test == "server-failure" else "playwright_failed"
        execution_receipt = (
            resources.run_root / "frontend/test-results" / project / "execution.json"
        )
        executed_ids, executed_skips, diagnostics, unexpected_failure_count = (
            read_execution_receipt(execution_receipt, execution.returncode)
        )
        if execution.returncode == 0 and (
            executed_ids != selected_ids or executed_skips != skipped_ids
        ):
            reason = "execution_selection_mismatch"
        elif execution.returncode == 0:
            status, reason, child_exit = "passed", None, 0
    except OwnedProcessInterrupted as interrupted:
        process_stopped = process_stopped and interrupted.process_group_stopped
        if interrupted.signal_number is None:
            status, reason, child_exit = "failed", "child_interrupted", 70
        else:
            status = "interrupted"
            reason = "signal"
            child_exit = 128 + interrupted.signal_number
    except RunnerInterrupted as interrupted:
        status, reason, child_exit = (
            "interrupted",
            "signal",
            128 + interrupted.signal_number,
        )
    except ProxyStartError as error:
        process_stopped = process_stopped and error.process_group_stopped
        if error.signal_number is None:
            reason = error.reason
        else:
            status, reason, child_exit = (
                "interrupted",
                "signal",
                128 + error.signal_number,
            )
    except ProvisioningError as error:
        cleanup = error.cleanup
        ownership = error.ownership
        if error.signal_number is None:
            reason = error.reason
        else:
            status, reason, child_exit = (
                "interrupted",
                "signal",
                128 + error.signal_number,
            )
    except (E2eContractError, PlaywrightReceiptError, RuntimeError) as error:
        reason = (
            preexecution_failure_reason(str(error))
            if resources is None and lane == "scripted" and project == "scripted-smoke"
            else str(error)
        )
    except OSError:
        reason = (
            "runner_preflight_failed"
            if resources is None and lane == "scripted" and project == "scripted-smoke"
            else "child_start_failed"
        )
    finally:
        with defer_cleanup_signals() as deferred, claims:
            try:
                proxy_stopped = stop_live_proxy(proxy)
            except BaseException:  # noqa: BLE001 - finalizer must continue
                proxy_stopped = False
            egress = read_proxy_receipt(proxy, proxy_stopped)
            process_stopped = process_stopped and proxy_stopped
            if resources is not None:
                auxiliary_removed = True
                auxiliary_preserved = True
                for auxiliary in (browser, inbox):
                    if auxiliary is not None:
                        removed, preserved = remove_owned_container(
                            auxiliary, resources.before_containers
                        )
                        auxiliary_removed &= removed
                        auxiliary_preserved &= preserved is True
                proxy_port_removed = browser is None
                if browser is not None:
                    with suppress(BaseException):
                        assert_ports_available((PROTECTED_PROXY_PORT,))
                        proxy_port_removed = True
                runner_receipts_published, export = publish_and_export_artifacts(
                    resources,
                    lane,
                    project,
                    secrets_to_scan,
                    diagnostics,
                    export_artifacts,
                )
                try:
                    cleanup = cleanup_resources(resources, process_stopped, lane)
                    if not proxy_port_removed:
                        cleanup["proxy_port_removed"] = False
                    if not auxiliary_removed:
                        cleanup["cleanup_container_removed"] = False
                    if not auxiliary_preserved:
                        cleanup["foreign_containers_preserved"] = False
                except BaseException:  # noqa: BLE001 - finalizer must emit conservative facts
                    cleanup = dict.fromkeys(empty_cleanup(), False)
        if deferred:
            strongest = max(deferred)
            status, reason, child_exit = "interrupted", "signal", 128 + strongest
        foreign_observation_required = (
            ownership["database"] or cleanup.get("foreign_containers_preserved") is not None
        )
        if not cleanup_passed(cleanup, resources_acquired=foreign_observation_required):
            if reason is not None:
                failure_before_cleanup = (
                    reason if reason in _RUN_FAILURES else preexecution_failure_reason(reason)
                )
            status, reason = "failed", "cleanup_failed"
        export_failed = (
            not export.secret_scan_passed
            or export.source_rejection is not None
            or not runner_receipts_published
        )
        if export_failed and resources is not None:
            status = "failed"
            if reason in {None, "not_started"}:
                reason = "artifact_export_failed"
        if final_run is not None and (
            export.attempt_id != final_run.attempt_id
            or export.export_directory_absolute is None
            or export.export_tree_sha256 is None
        ):
            status, reason = "failed", "final_export_binding_invalid"
        if lane == "live" and status == "passed" and not live_egress_passed(egress):
            status, reason = "failed", "egress_receipt_invalid"
    keep_out_of_manifest(*secrets_to_scan)
    manifest = build_manifest(
        lane=lane,
        project=project,
        status=status,
        failure_reason=reason,
        child_exit_code=child_exit,
        self_test=self_test,
        selected_ids=selected_ids,
        executed_ids=executed_ids,
        skipped_ids=skipped_ids,
        unexpected_failures=diagnostics,
        unexpected_failure_count=unexpected_failure_count,
        facts=resource_facts(resources, run_id),
        export=export,
        egress=egress,
        ownership=ownership,
        cleanup=cleanup,
        final_run=final_run,
    )
    if resources is not None and resources.portless:
        frontend, backend, port = portless_ports(run_id)
        manifest.update(frontend_port=frontend, backend_port=backend, portless_port=port)
    if failure_before_cleanup is not None:
        manifest["failure_before_cleanup"] = failure_before_cleanup
    return manifest, child_exit if status == "interrupted" else (0 if status == "passed" else 1)


if __name__ == "__main__":
    raise SystemExit(run_cli(_run))
