from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from godoo.testcontainers.container import OdooTestContainer
from godoo.testcontainers.seed_resolver import SeedInfo

if TYPE_CHECKING:
    from pathlib import Path


class TestOdooTestContainerDefaults:
    def test_default_options(self) -> None:
        c = OdooTestContainer(properties={})
        assert c._modules == []
        assert c._database == "test_odoo"
        assert c._admin_password == "admin"
        assert c._startup_timeout == 300

    def test_default_env_is_empty(self) -> None:
        c = OdooTestContainer(properties={})
        assert c._env == {}

    def test_custom_options(self) -> None:
        c = OdooTestContainer(
            modules=["crm", "sale"],
            database="mydb",
            admin_password="secret",
            startup_timeout=120,
            properties={},
        )
        assert c._modules == ["crm", "sale"]
        assert c._database == "mydb"
        assert c._admin_password == "secret"
        assert c._startup_timeout == 120

    def test_custom_env(self) -> None:
        c = OdooTestContainer(env={"LOG_LEVEL": "debug"}, properties={})
        assert c._env == {"LOG_LEVEL": "debug"}

    def test_modules_default_is_independent(self) -> None:
        c1 = OdooTestContainer(properties={})
        c2 = OdooTestContainer(properties={})
        c1._modules.append("crm")
        assert c2._modules == []


class TestOdooTestContainerNewParams:
    def test_addons_path_default_none(self) -> None:
        c = OdooTestContainer(properties={})
        assert c._addons_path is None

    def test_snapshot_default_true(self) -> None:
        c = OdooTestContainer(properties={})
        assert c._snapshot_enabled is True

    def test_snapshot_false(self) -> None:
        c = OdooTestContainer(snapshot=False, properties={})
        assert c._snapshot_enabled is False

    def test_cache_dir_default_none(self) -> None:
        c = OdooTestContainer(properties={})
        assert c._cache_dir is None

    def test_addons_path_single(self, tmp_path: Path) -> None:
        c = OdooTestContainer(addons_path=tmp_path, properties={})
        assert c._addons_path == tmp_path

    def test_addons_path_list(self, tmp_path: Path) -> None:
        paths = [tmp_path / "a", tmp_path / "b"]
        c = OdooTestContainer(addons_path=paths, properties={})
        assert c._addons_path == paths

    def test_cache_dir_custom(self, tmp_path: Path) -> None:
        c = OdooTestContainer(cache_dir=tmp_path, properties={})
        assert c._cache_dir == tmp_path


async def test_start_failure_cleans_created_containers() -> None:
    network = MagicMock()
    pg = MagicMock()
    pg.with_network.return_value = pg
    pg.with_network_aliases.return_value = pg
    pg.with_command.return_value = pg
    odoo = MagicMock()
    for name in ("with_env", "with_exposed_ports", "with_command", "with_network"):
        getattr(odoo, name).return_value = odoo
    odoo.get_container_host_ip.return_value = "127.0.0.1"
    odoo.get_exposed_port.return_value = "8069"
    module = "godoo.testcontainers.container"
    with (
        patch(f"{module}.Network", return_value=network),
        patch(f"{module}.PostgresContainer", return_value=pg),
        patch(f"{module}.DockerContainer", return_value=odoo),
        patch.object(OdooTestContainer, "_wait_for_odoo_ready", new=AsyncMock(side_effect=ValueError("not ready"))),
        pytest.raises(ValueError, match="not ready"),
    ):
        await OdooTestContainer(snapshot=False, properties={}).start()
    pg.stop.assert_called_once()
    odoo.stop.assert_called_once()
    network.remove.assert_called_once()


@pytest.mark.parametrize("seeded", [False, True])
def test_postgres_runs_without_durability_flushes(seeded: bool) -> None:
    seed = SeedInfo(seed_image="seed:test", seed_modules=[]) if seeded else None
    module = "godoo.testcontainers.container"
    with (
        patch(f"{module}.PostgresContainer") as cold,
        patch(f"{module}.DockerContainer") as warm,
        patch(f"{module}.ExecWaitStrategy") as tcp_wait,
    ):
        builder = cold if seeded is False else warm
        pg = builder.return_value
        for name in ("with_env", "with_exposed_ports", "with_network", "with_network_aliases", "with_command"):
            getattr(pg, name).return_value = pg
        OdooTestContainer(properties={})._postgres_builder(seed, MagicMock(), None)
    command = " ".join(pg.with_command.call_args.args[0])
    assert command == "postgres -c fsync=off -c synchronous_commit=off -c full_page_writes=off"
    if seeded:
        tcp_wait.assert_called_once_with(["pg_isready", "-h", "127.0.0.1"])
        pg.waiting_for.assert_called_once_with(tcp_wait.return_value.with_startup_timeout.return_value)
