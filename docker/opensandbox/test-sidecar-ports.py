import logging
import unittest
from datetime import UTC, datetime
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import Mock, patch

from docker.errors import APIError, DockerException
from fastapi import HTTPException
from requests import Response

runtime = import_module("opensandbox_server.services.docker.docker_service")
ports = import_module("opensandbox_server.services.docker.port_allocator")


def failure(message="bind: address already in use", *, stage="start", status=500):
    response = Response()
    response.status_code = status
    response.url = f"http+docker://localhost/v1.51/containers/sidecar/{stage}"
    return APIError("Docker error", response=response, explanation=message)


class EvaluationPorts(unittest.TestCase):
    def setUp(self):
        self.request = runtime.CreateSandboxRequest.model_validate(
            {
                "image": {"uri": "synthetic"},
                "entrypoint": ["python"],
                "timeout": 90,
                "resourceLimits": {"cpu": "1", "memory": "256Mi"},
                "networkPolicy": {"defaultAction": "deny", "egress": []},
                "metadata": {"app": "moldy", "kind": "skill_evaluation_agent"},
            }
        )
        service = object.__new__(runtime.DockerSandboxService)
        service.docker_client = Mock()
        service.network_mode = "bridge"
        service.app_config = SimpleNamespace(
            docker=SimpleNamespace(
                port_range_min=20000,
                port_range_max=29999,
                publish_host="127.0.0.1",
                sandbox_binds=[],
            ),
            egress=SimpleNamespace(
                image="local",
                mode="dns+nft",
                disable_ipv6=False,
                otlp_endpoint=None,
                upstream_proxy=None,
                readiness_timeout_seconds=30,
            ),
        )
        service._build_labels_and_env = Mock(return_value=({}, []))
        service._resolve_image_auth = Mock(return_value=("local", None))
        service._ensure_image_available = Mock()
        service._prepare_ossfs_mounts = Mock(return_value=[])
        service._build_volume_binds = Mock(return_value=[])
        service._base_host_config_kwargs = Mock(return_value={})
        service._resolve_platform_for_container = Mock(return_value=None)
        service._release_ossfs_mounts = Mock()
        service._cleanup_managed_volumes = Mock()
        service._wait_for_egress_sidecar_ready = Mock()
        self.workloads = {}
        service._create_and_start_container = self.start_workload
        self.service = service
        self.client = service.docker_client
        self.client.api.create_host_config.side_effect = lambda **config: config
        self.client.api.create_container.return_value = {"Id": "sidecar"}
        self.client.containers.list.return_value = []
        self.sidecar = self.client.containers.get.return_value
        self.sidecar.id = "sidecar"
        self.addCleanup(self.assertFalse, ports._RESERVED_HOST_PORTS)

    def start_workload(self, sandbox_id, image, entrypoint, labels, env, config, *args, **kwargs):
        self.assertNotIn(sandbox_id, self.workloads)
        self.workloads[sandbox_id] = labels, config
        return Mock()

    def provision(self):
        with (
            patch.object(ports, "_port_is_free", return_value=True),
            patch.object(
                ports.random,
                "randint",
                side_effect=[
                    21000,
                    21001,
                    21002,
                    21000,
                    21003,
                    21004,
                    21005,
                    21004,
                    21006,
                    21007,
                    21008,
                ],
            ),
        ):
            return self.service._provision_sandbox(
                "evaluation", self.request, datetime.now(UTC), None, (None, None, None)
            )

    def test_new_bindings_before_the_only_workload(self):
        self.sidecar.start.side_effect = [failure(), failure("port is already allocated"), None]
        self.assertEqual(self.provision().id, "evaluation")
        containers = self.client.api.create_container.call_args_list
        self.assertEqual(containers[-1].kwargs["environment"], containers[0].kwargs["environment"])
        self.assertEqual(containers[-1].kwargs["name"], "sandbox-egress-evaluation")
        bindings = containers[-1].kwargs["host_config"]["port_bindings"]
        self.assertEqual(bindings["44772"], ("127.0.0.1", 21006))
        self.assertEqual(bindings["8080"], ("127.0.0.1", 21007))
        self.assertEqual(bindings["18080"], ("127.0.0.1", 21008))
        ready = self.service._wait_for_egress_sidecar_ready
        self.assertEqual(ready.call_args.args[:2], ("evaluation", 21008))
        labels, config = self.workloads["evaluation"]
        self.assertEqual(labels[runtime.SANDBOX_EMBEDDING_PROXY_PORT_LABEL], "21006")
        self.assertEqual(labels[runtime.SANDBOX_HTTP_PORT_LABEL], "21007")
        self.assertIn("NET_ADMIN", config["cap_drop"])

    def test_exhaustion_does_not_start_the_workload(self):
        self.sidecar.start.side_effect = [failure()] * ports.MAX_PORT_PUBLISH_ATTEMPTS + [None]
        with self.assertRaises(HTTPException):
            self.provision()
        self.assertFalse(self.workloads)
        self.service._cleanup_managed_volumes.assert_called_with(
            "evaluation", ["opensandbox-runtime-evaluation"]
        )

    def test_ambiguous_or_unrelated_error_stops(self):
        for exc in [
            failure("permission denied"),
            failure("unknown"),
            failure(stage="create"),
            failure(status=403),
            HTTPException(500, "bind: address already in use"),
        ]:
            with self.subTest(error=str(exc)), self.assertRaises(HTTPException):
                self.sidecar.start.side_effect = [exc, None]
                self.provision()
        self.assertFalse(self.workloads)

    def test_unconfirmed_cleanup_stops(self):
        self.sidecar.start.side_effect = [failure(), None]
        self.client.containers.list.return_value = [self.sidecar]
        with self.assertRaises(HTTPException):
            self.provision()
        self.client.containers.list.assert_called_with(
            all=True, filters={"label": f"{runtime.EGRESS_SIDECAR_LABEL}=evaluation"}
        )
        self.assertFalse(self.workloads)

    def test_unavailable_inventory_preserves_original_failure(self):
        self.sidecar.start.side_effect = [failure(), None]
        self.client.containers.list.side_effect = DockerException("unavailable")
        with self.assertRaises(HTTPException) as error:
            self.provision()
        self.assertIsInstance(error.exception.__cause__, APIError)
        self.assertFalse(self.workloads)

    def test_readiness_failure_is_not_a_port_conflict(self):
        self.service._wait_for_egress_sidecar_ready.side_effect = [
            HTTPException(500, "not ready"),
            None,
        ]
        with self.assertRaises(HTTPException) as error:
            self.provision()
        self.assertEqual(error.exception.detail, "not ready")
        self.assertFalse(self.workloads)

    def test_no_second_allocation_does_not_leak_the_first_reservation(self):
        self.sidecar.start.side_effect = [failure(), None]
        with (
            patch.object(ports, "allocate_host_port", side_effect=[21000, 21001, 21002, None]),
            self.assertRaises(HTTPException) as error,
        ):
            self.provision()
        self.assertEqual(
            error.exception.detail,
            {
                "code": runtime.SandboxErrorCodes.CONTAINER_START_FAILED,
                "message": "Failed to allocate host ports for sandbox container.",
            },
        )
        self.assertFalse(self.workloads)

    def test_unrelated_consumer_keeps_original_behavior(self):
        self.request.metadata = {"app": "moldy", "kind": "other"}
        self.sidecar.start.side_effect = [failure(), None]
        with self.assertRaises(HTTPException):
            self.provision()
        self.assertFalse(self.workloads)


if __name__ == "__main__":
    logging.getLogger(runtime.__name__).setLevel(logging.ERROR)
    unittest.main()
