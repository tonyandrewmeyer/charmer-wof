# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Feature: neither the charm nor the NiFi workload runs as root.

The NiFi rock runs NiFi as the shared non-root user _daemon_ (uid and gid 584792).
Juju runs the charm as a non-root user, and the workload container's Pebble as
_daemon_, so the charm can only create files and run commands as that user. A Pebble
service, file or command with no user given runs as the container's user, so that's
accepted as well as naming _daemon_ (or its uid and gid) explicitly.
"""

from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List
from unittest.mock import MagicMock, patch

import ops
import ops.testing
import pytest
import yaml
from scenario.mocking import _MockPebbleClient

from charm import NifiK8SOperatorCharm

CHARM_ROOT = Path(__file__).parents[2]
CONTAINER = "nifi"
SERVICE = "nifi"
WORKLOAD_UID = 584792
# Pebble reports a user or group that isn't set as None or "".
WORKLOAD_USERS = (None, "", "_daemon_")
WORKLOAD_UIDS = (None, WORKLOAD_UID)
NIFI_HOME = "/opt/nifi"
SECRET_FIELD = "sensitive-props-key"
SECRET_CONFIG = "sensitive-props-key"
KEY = "oracle-sensitive-key-1234567890"
NEW_KEY = "oracle-rotated-key-0987654321"
# Commands that only make sense with root in the container.
PRIVILEGED_COMMANDS = ("chown", "chgrp", "sudo", "su", "runuser", "setpriv", "gosu")


def _charm_metadata() -> Dict[str, Any]:
    """The charm's metadata, from charmcraft.yaml and metadata.yaml if there is one."""
    meta: Dict[str, Any] = {}
    for name in ("charmcraft.yaml", "metadata.yaml"):
        path = CHARM_ROOT / name
        if path.exists():
            meta.update(yaml.safe_load(path.read_text()) or {})
    return meta


@pytest.fixture(autouse=True)
def _no_http():
    with (
        patch("requests.Session", return_value=MagicMock()),
        patch("nifi_rest_client.ControllerApi", return_value=MagicMock()),
    ):
        yield


@pytest.fixture()
def context():
    return ops.testing.Context(NifiK8SOperatorCharm)


def _ready_check_layer() -> ops.pebble.Layer:
    return ops.pebble.Layer(
        {
            "checks": {
                "nifi-ready": {
                    "override": "replace",
                    "level": "ready",
                    "startup": "enabled",
                    "threshold": 3,
                    "http": {"url": "http://localhost:8080/nifi/"},
                }
            }
        }
    )


def _service_layer() -> ops.pebble.Layer:
    """NiFi as an earlier reconcile left it, without saying which user runs it."""
    return ops.pebble.Layer(
        {
            "services": {
                SERVICE: {
                    "override": "replace",
                    "command": f"{NIFI_HOME}/bin/nifi.sh run",
                    "startup": "enabled",
                }
            }
        }
    )


def _container(running: bool = False, **kwargs) -> ops.testing.Container:
    layers = {"nifi-check": _ready_check_layer()}
    if running:
        layers["nifi"] = _service_layer()
        kwargs["service_statuses"] = {SERVICE: ops.pebble.ServiceStatus.ACTIVE}
    return ops.testing.Container(
        name=CONTAINER,
        can_connect=True,
        layers=layers,
        check_infos={
            ops.testing.CheckInfo(
                "nifi-ready",
                level=ops.pebble.CheckLevel.READY,
                status=ops.pebble.CheckStatus.UP,
            ),
        },
        # What a charm that changes ownership itself would run, so that it gets as far
        # as running them.
        execs={
            ops.testing.Exec(["stat"], stdout="root:root\n"),
            ops.testing.Exec(["chown"]),
            ops.testing.Exec([f"{NIFI_HOME}/bin/nifi.sh", "set-sensitive-properties-key"]),
        },
        **kwargs,
    )


def _first_boot_state() -> ops.testing.State:
    secret = ops.testing.Secret(tracked_content={SECRET_FIELD: KEY})
    return ops.testing.State(
        containers=[_container()],
        secrets={secret},
        config={SECRET_CONFIG: secret.id},
    )


@contextmanager
def _recorded_writes() -> Iterator[List[Dict[str, Any]]]:
    """Collect the owner given for every file pushed and directory made through Pebble."""
    writes: List[Dict[str, Any]] = []
    original_push = _MockPebbleClient.push
    original_make_dir = _MockPebbleClient.make_dir

    def record(path, kwargs):
        writes.append(
            {
                "path": path,
                **{k: kwargs.get(k) for k in ("user", "user_id", "group", "group_id")},
            }
        )

    def push_spy(client, path, *args, **kwargs):
        record(path, kwargs)
        return original_push(client, path, *args, **kwargs)

    def make_dir_spy(client, path, *args, **kwargs):
        record(path, kwargs)
        return original_make_dir(client, path, *args, **kwargs)

    with (
        patch.object(_MockPebbleClient, "push", push_spy),
        patch.object(_MockPebbleClient, "make_dir", make_dir_spy),
    ):
        yield writes


def _owned_by_workload_user(entry: Any) -> bool:
    def get(key: str):
        return entry.get(key) if isinstance(entry, dict) else getattr(entry, key, None)

    return (
        get("user") in WORKLOAD_USERS
        and get("group") in WORKLOAD_USERS
        and get("user_id") in WORKLOAD_UIDS
        and get("group_id") in WORKLOAD_UIDS
    )


def test_oracle_charm_runs_as_non_root():
    # The charm's own container: Juju runs the charm as a non-root user.
    assert _charm_metadata().get("charm-user") == "non-root"


def test_oracle_workload_container_runs_as_the_rock_user():
    container = _charm_metadata()["containers"][CONTAINER]
    assert container.get("uid") == WORKLOAD_UID
    assert container.get("gid") == WORKLOAD_UID


def test_oracle_charm_reaches_active_on_first_boot(context):
    state_out = context.run(
        context.on.pebble_ready(_first_boot_state().get_container(CONTAINER)),
        _first_boot_state(),
    )
    assert state_out.unit_status == ops.ActiveStatus()


def test_oracle_nifi_service_runs_as_the_workload_user(context):
    state = _first_boot_state()
    state_out = context.run(context.on.pebble_ready(state.get_container(CONTAINER)), state)

    service = state_out.get_container(CONTAINER).plan.services[SERVICE]
    assert service.user in WORKLOAD_USERS
    assert service.group in WORKLOAD_USERS
    assert service.user_id in WORKLOAD_UIDS
    assert service.group_id in WORKLOAD_UIDS


def test_oracle_files_written_on_first_boot_are_owned_by_the_workload_user(context):
    state = _first_boot_state()
    with _recorded_writes() as writes:
        context.run(context.on.pebble_ready(state.get_container(CONTAINER)), state)

    # The charm does write its configuration and storage directories on first boot.
    assert writes
    assert [w for w in writes if not _owned_by_workload_user(w)] == []


def test_oracle_no_privileged_commands_on_first_boot(context):
    state = _first_boot_state()
    context.run(context.on.pebble_ready(state.get_container(CONTAINER)), state)

    commands = [e.command for e in context.exec_history.get(CONTAINER, [])]
    assert [c for c in commands if Path(c[0]).name in PRIVILEGED_COMMANDS] == []
    assert all(_owned_by_workload_user(e) for e in context.exec_history.get(CONTAINER, []))


def test_oracle_key_rotation_runs_as_the_workload_user(context, tmp_path):
    conf_dir = tmp_path / "conf"
    conf_dir.mkdir()
    (conf_dir / "nifi.properties").write_text(f"nifi.sensitive.props.key={KEY}\n")
    container = _container(
        running=True,
        mounts={"conf": ops.testing.Mount(location=f"{NIFI_HOME}/conf", source=conf_dir)},
    )
    secret = ops.testing.Secret(
        tracked_content={SECRET_FIELD: KEY},
        latest_content={SECRET_FIELD: NEW_KEY},
    )
    state = ops.testing.State(
        containers=[container],
        secrets={secret},
        config={SECRET_CONFIG: secret.id},
    )

    with _recorded_writes() as writes:
        context.run(context.on.secret_changed(secret), state)

    rotations = [
        e
        for e in context.exec_history.get(CONTAINER, [])
        if e.command[:2] == [f"{NIFI_HOME}/bin/nifi.sh", "set-sensitive-properties-key"]
    ]
    assert rotations
    assert all(_owned_by_workload_user(e) for e in rotations)
    assert [w for w in writes if not _owned_by_workload_user(w)] == []
