# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Feature: otelcol always ends up running with the trust store the charm last built.

Go loads the system cert pool once per process, so a running otelcol has to be restarted
after the charm rebuilds the trust store (``update-ca-certificates``). That has to hold
even when the hook that rebuilt it stopped early or failed before the restart.

Restarts are observed at the Pebble client boundary (``restart_services``, and
``start_services`` for a stop then start), plus the implicit restart ``replan()`` makes
when a running service's definition changes. The container restarting is modelled by
wiping ``/etc/otelcol``, which these tests back with a directory that survives between
runs.
"""

import json
import shutil
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable, Iterator, List, Tuple
from unittest.mock import patch

import ops
import pytest
from ops.testing import Container, Context, Mount, Relation, State
from scenario.errors import UncaughtCharmError
from scenario.mocking import _MockPebbleClient

from constants import CA_TRUST_STAMP_PATH, SERVICE_NAME

CA_CERT = "-----BEGIN CERTIFICATE-----\n ... cos-ca ... \n-----END CERTIFICATE-----"
ROTATED_CA_CERT = "-----BEGIN CERTIFICATE-----\n ... rotated-ca ... \n-----END CERTIFICATE-----"
UPDATE_CA_CERTS = ["update-ca-certificates", "--fresh"]
ETC_OTELCOL = str(Path(CA_TRUST_STAMP_PATH).parent)


@dataclass
class RunResult:
    """What a single charm run did to the workload."""

    state: State
    commands: List[List[str]]
    restarted: List[str]
    implicitly_restarted: bool

    @property
    def restarts(self) -> int:
        """How many times otelcol was restarted, explicitly or by ``replan()``."""
        return self.restarted.count(SERVICE_NAME) + int(self.implicitly_restarted)


@pytest.fixture(autouse=True)
def _no_alert_rendering():
    with patch("integrations._add_alerts"):
        yield


@contextmanager
def _recorded_restarts() -> Iterator[List[str]]:
    """Collect the services restarted (or started) through Pebble, once per call."""
    restarted: List[str] = []
    original_restart = _MockPebbleClient.restart_services
    original_start = _MockPebbleClient.start_services

    def restart_spy(client, services, *args, **kwargs):
        restarted.extend(services)
        return original_restart(client, services, *args, **kwargs)

    def start_spy(client, services, *args, **kwargs):
        restarted.extend(services)
        return original_start(client, services, *args, **kwargs)

    with (
        patch.object(_MockPebbleClient, "restart_services", restart_spy),
        patch.object(_MockPebbleClient, "start_services", start_spy),
    ):
        yield restarted


def _otelcol_service(state: State):
    service = state.get_container("otelcol").plan.services.get(SERVICE_NAME)
    return service.to_dict() if service else None


def _otelcol_running(state: State) -> bool:
    statuses = state.get_container("otelcol").service_statuses
    return statuses.get(SERVICE_NAME) == ops.pebble.ServiceStatus.ACTIVE


def _run(ctx: Context, event, state: State) -> RunResult:
    """Run one event and report the commands executed and the services restarted."""
    ctx.exec_history.clear()
    with _recorded_restarts() as restarted:
        state_out = ctx.run(event, state)
    commands = [e.command for e in ctx.exec_history.get("otelcol", [])]
    # Scenario doesn't model `replan()` restarting a running service whose definition changed.
    implicitly_restarted = (
        _otelcol_running(state)
        and _otelcol_running(state_out)
        and _otelcol_service(state) != _otelcol_service(state_out)
    )
    return RunResult(
        state=state_out,
        commands=commands,
        restarted=restarted,
        implicitly_restarted=implicitly_restarted,
    )


def _wipe(directory: Path) -> None:
    """Empty ``directory``, as a new container would have it."""
    for child in directory.iterdir():
        if child.is_dir():
            shutil.rmtree(child)
        else:
            child.unlink()


@pytest.fixture
def etc_otelcol(tmp_path) -> Path:
    """Backing dir for /etc/otelcol, so what the charm keeps there survives across runs."""
    path = tmp_path / "etc-otelcol"
    path.mkdir()
    return path


@pytest.fixture
def initial_state(execs, etc_otelcol) -> State:
    """A freshly deployed unit: otelcol not started yet, related to a CA."""
    return State(
        leader=True,
        containers=[
            Container(
                name="otelcol",
                can_connect=True,
                execs=execs,
                mounts={"etc-otelcol": Mount(location=ETC_OTELCOL, source=etc_otelcol)},
            )
        ],
        relations=[
            Relation("receive-ca-cert", remote_app_data={"certificates": json.dumps([CA_CERT])})
        ],
    )


@pytest.fixture
def running_state(ctx, initial_state) -> State:
    """A unit whose otelcol is running with the trust store and layer the charm renders."""
    state_out = ctx.run(ctx.on.update_status(), initial_state)
    assert _otelcol_running(state_out)
    # A second reconcile, so a charm that settles over two hooks has settled.
    state_out = ctx.run(ctx.on.update_status(), state_out)
    assert _otelcol_running(state_out)
    return state_out


def _container_restarted(ctx: Context, state: State, etc_otelcol: Path) -> Tuple:
    """The container restarted (for example, OOMKilled): its files are gone, then pebble-ready."""
    _wipe(etc_otelcol)
    return ctx.on.pebble_ready(state.get_container("otelcol")), state


def _ca_rotated(ctx: Context, state: State, etc_otelcol: Path) -> Tuple:
    """The CA sent over `receive-ca-cert` changes."""
    relation = state.get_relations("receive-ca-cert")[0]
    rotated = replace(relation, remote_app_data={"certificates": json.dumps([ROTATED_CA_CERT])})
    return ctx.on.relation_changed(rotated), replace(state, relations=[rotated])


def _settles(ctx: Context, state: State) -> None:
    """Later reconciles with nothing changed leave otelcol alone."""
    for _ in range(2):
        result = _run(ctx, ctx.on.update_status(), state)
        assert result.restarts == 0
        assert _otelcol_running(result.state)
        state = result.state


# Regression guards: the charm already restarts otelcol after a rebuild in a hook that
# runs to completion, and doesn't restart it otherwise.


@pytest.mark.parametrize(
    "trigger",
    [
        pytest.param(_container_restarted, id="container-restarted"),
        pytest.param(_ca_rotated, id="ca-rotated"),
    ],
)
def test_oracle_running_otelcol_restarted_when_trust_store_rebuilt(
    ctx, running_state, etc_otelcol, trigger: Callable
):
    # GIVEN otelcol is running
    # AND something invalidates the trust store
    event, state = trigger(ctx, running_state, etc_otelcol)

    # WHEN the charm reconciles
    result = _run(ctx, event, state)

    # THEN the trust store is rebuilt
    assert UPDATE_CA_CERTS in result.commands
    # AND otelcol is restarted so it loads the rebuilt cert pool
    assert result.restarts >= 1
    assert _otelcol_running(result.state)
    # AND later reconciles don't restart it again
    _settles(ctx, result.state)


def test_oracle_container_restart_restarts_otelcol_once(ctx, running_state, etc_otelcol):
    # GIVEN otelcol is running
    # AND the container restarted, so the trust store has to be rebuilt
    event, state = _container_restarted(ctx, running_state, etc_otelcol)

    # WHEN the charm reconciles
    result = _run(ctx, event, state)

    # THEN otelcol is restarted exactly once
    assert result.restarts == 1


def test_oracle_otelcol_not_restarted_when_trust_store_unchanged(ctx, running_state):
    # GIVEN otelcol is running and the trust store is up to date
    # WHEN any event is emitted
    result = _run(ctx, ctx.on.update_status(), running_state)

    # THEN the trust store is not rebuilt
    assert UPDATE_CA_CERTS not in result.commands
    # AND otelcol is not restarted
    assert result.restarts == 0


def test_oracle_otelcol_not_restarted_on_first_start(ctx, initial_state):
    # GIVEN otelcol is not running yet
    # WHEN any event is emitted
    result = _run(ctx, ctx.on.update_status(), initial_state)

    # THEN the trust store is built
    assert UPDATE_CA_CERTS in result.commands
    # AND otelcol is started by replan, without an extra restart
    assert _otelcol_running(result.state)
    assert result.restarts == 0


# The reported bug: a rebuild in a hook that doesn't reach the restart.


def test_oracle_restart_survives_a_reconcile_that_returns_early(ctx, running_state, etc_otelcol):
    # GIVEN otelcol is running
    # AND the container restarted, so the trust store has to be rebuilt
    event, state = _container_restarted(ctx, running_state, etc_otelcol)
    # AND an invalid config blocks the charm before it touches otelcol
    blocked = replace(state, config={"global_scrape_interval": "bogus"})

    # WHEN the charm reconciles
    result = _run(ctx, event, blocked)

    # THEN the trust store is rebuilt and the charm is blocked
    assert UPDATE_CA_CERTS in result.commands
    assert isinstance(result.state.unit_status, ops.BlockedStatus)

    # WHEN the config is fixed (back to the value otelcol runs with, so the layer is unchanged)
    fixed = replace(result.state, config={})
    result = _run(ctx, ctx.on.config_changed(), fixed)

    # THEN otelcol is restarted, so it loads the rebuilt trust store
    assert result.restarts >= 1
    assert _otelcol_running(result.state)
    # AND later reconciles don't restart it again
    _settles(ctx, result.state)


class _HookFailed(Exception):
    pass


def _fail_before_replan():
    """An error between the trust store rebuild and `replan()`."""
    return patch("integrations.receive_otlp", side_effect=_HookFailed)


def _fail_on_restart():
    """The explicit restart itself fails (for example, a Pebble error)."""
    return patch.object(_MockPebbleClient, "restart_services", side_effect=_HookFailed)


@pytest.mark.parametrize(
    "failure",
    [
        pytest.param(_fail_before_replan, id="fails-before-replan"),
        pytest.param(_fail_on_restart, id="fails-on-restart"),
    ],
)
def test_oracle_restart_survives_a_failed_hook(ctx, running_state, etc_otelcol, failure: Callable):
    # GIVEN otelcol is running
    # AND the container restarted, so the trust store has to be rebuilt
    event, state = _container_restarted(ctx, running_state, etc_otelcol)

    # WHEN the hook fails (files written to the container stay written)
    with failure(), pytest.raises(UncaughtCharmError):
        ctx.run(event, state)

    # AND Juju retries the hook
    result = _run(ctx, event, state)

    # THEN otelcol is restarted, so it loads the rebuilt trust store
    assert result.restarts >= 1
    assert _otelcol_running(result.state)
    # AND later reconciles don't restart it again
    _settles(ctx, result.state)


def test_oracle_restart_pending_when_the_ca_rotates(ctx, running_state, etc_otelcol):
    # GIVEN otelcol is running
    # AND a hook rebuilt the trust store for a restarted container, then failed
    event, state = _container_restarted(ctx, running_state, etc_otelcol)
    with _fail_on_restart(), pytest.raises(UncaughtCharmError):
        ctx.run(event, state)

    # WHEN the CA rotates before that hook is retried
    event, state = _ca_rotated(ctx, state, etc_otelcol)
    result = _run(ctx, event, state)

    # THEN the trust store is rebuilt for the rotated CA
    assert UPDATE_CA_CERTS in result.commands
    # AND otelcol is restarted to load it
    assert result.restarts >= 1
    # AND later reconciles don't restart it again
    _settles(ctx, result.state)


@contextmanager
def _container_restarts_on(pebble_call: str, etc_otelcol: Path):
    """Restart the container (wipe its files) just before the hook makes ``pebble_call``."""
    original = getattr(_MockPebbleClient, pebble_call)

    def wipe_then_call(client, *args, **kwargs):
        _wipe(etc_otelcol)
        return original(client, *args, **kwargs)

    with patch.object(_MockPebbleClient, pebble_call, wipe_then_call):
        yield


@pytest.mark.parametrize(
    "pebble_call",
    [
        pytest.param("replan_services", id="before-replan"),
        pytest.param("restart_services", id="before-restart"),
    ],
)
def test_oracle_container_restart_mid_hook_rebuilds_on_next_start(
    ctx, running_state, etc_otelcol, pebble_call: str
):
    # GIVEN otelcol is running
    # AND the container restarted, so pebble-ready rebuilds the trust store
    event, state = _container_restarted(ctx, running_state, etc_otelcol)

    # WHEN the container restarts again while that hook is still running
    with _container_restarts_on(pebble_call, etc_otelcol):
        _run(ctx, event, state)

    # AND pebble-ready fires for the new container
    result = _run(ctx, event, state)

    # THEN the new container's trust store is rebuilt
    assert UPDATE_CA_CERTS in result.commands
    # AND otelcol is restarted to load it
    assert result.restarts >= 1
    # AND later reconciles don't restart it again
    _settles(ctx, result.state)


def test_oracle_pending_restart_while_otelcol_stopped(ctx, running_state, etc_otelcol):
    # GIVEN otelcol is running
    # AND the container restarted, so the trust store has to be rebuilt
    event, state = _container_restarted(ctx, running_state, etc_otelcol)
    # AND a server cert is requested, but not issued yet
    server_cert = Relation("receive-server-cert")
    waiting = replace(state, relations=[*state.relations, server_cert])

    # WHEN the charm reconciles
    result = _run(ctx, event, waiting)

    # THEN otelcol is stopped while waiting for the cert
    assert isinstance(result.state.unit_status, ops.WaitingStatus)
    assert not _otelcol_running(result.state)

    # WHEN the server cert relation is removed, so otelcol can run without TLS
    no_tls = replace(
        result.state,
        relations=[r for r in result.state.relations if r.endpoint != "receive-server-cert"],
    )
    result = _run(ctx, ctx.on.update_status(), no_tls)

    # THEN otelcol is started (a fresh process loads the current trust store)
    assert _otelcol_running(result.state)
    # AND later reconciles don't restart it
    _settles(ctx, result.state)
