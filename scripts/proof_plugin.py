#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.14"
# dependencies = []
# ///
"""Installed-wheel integration observer; exact owned resource tracking and cleanup."""

from __future__ import annotations

import contextlib
import os
import sys
from pathlib import Path

import httpx
from docker.errors import NotFound
from godoo.testcontainers import OdooTestContainer
from testcontainers.core.container import DockerContainer
from testcontainers.core.network import Network

import docker

EVIDENCE = Path(os.environ["GODOO_PROOF_EVIDENCE"])
MAJOR = int(os.environ["GODOO_PROOF_MAJOR"])
RESOURCES = {"containers": [], "networks": []}
VALIDATED_START = False


def pytest_configure(config):
    assert MAJOR in (18, 19), "unsupported verification major before provisioning"
    import godoo.testcontainers

    assert Path(godoo.testcontainers.__file__).is_relative_to(Path(sys.prefix))
    original_container = DockerContainer.start
    original_network = Network.create
    original_start = OdooTestContainer.start

    def container_start(self):
        try:
            return original_container(self)
        finally:
            with contextlib.suppress(Exception):
                wrapped = self.get_wrapped_container()
                RESOURCES["containers"].append(wrapped.id)

    def network_create(self):
        try:
            return original_network(self)
        finally:
            with contextlib.suppress(Exception):
                RESOURCES["networks"].append(self.id)

    async def observed_start(self):
        global VALIDATED_START

        started = await original_start(self)
        try:
            async with httpx.AsyncClient() as http:
                response = await http.post(
                    f"{started.url}/web/webclient/version_info",
                    json={
                        "jsonrpc": "2.0",
                        "method": "call",
                        "params": {},
                        "id": 1,
                    },
                )
                response.raise_for_status()
                version = response.json()["result"]
            assert version["server_version_info"][0] == MAJOR, version
            modules = await started.module_manager.list_modules(state="installed")
            assert any(module["name"] == "base" for module in modules)
            VALIDATED_START = True
        except BaseException:
            await started.cleanup()
            raise
        return started

    DockerContainer.start = container_start
    Network.create = network_create
    OdooTestContainer.start = observed_start


def pytest_sessionfinish(session, exitstatus):
    # Only the exact IDs observed from this process are eligible for rescue cleanup.
    client = docker.from_env()
    leaked = []
    errors = []
    for kind in ("containers", "networks"):
        for resource_id in RESOURCES[kind]:
            try:
                resource = getattr(client, kind).get(resource_id)
                leaked.append(resource_id)
                if kind == "containers":
                    logs = resource.logs()
                    (EVIDENCE / f"container-{resource_id[:12]}.log").write_bytes(logs)
                    print(f"Leaked container {resource_id}: {logs[-2000:].decode(errors='replace')}", file=sys.stderr)
                    resource.remove(force=True, v=True)
                else:
                    resource.remove()
            except NotFound:
                pass
            except Exception as exc:
                errors.append(f"{resource_id}: {exc}")
    remaining = []
    for kind in ("containers", "networks"):
        for resource_id in RESOURCES[kind]:
            try:
                getattr(client, kind).get(resource_id)
                remaining.append(resource_id)
            except NotFound:
                pass
    client.close()
    if errors or remaining or not VALIDATED_START or leaked:
        print(f"Odoo verification failed: {VALIDATED_START=}, {leaked=}, {errors=}, {remaining=}", file=sys.stderr)
        session.exitstatus = 1
