"""The changes after the 2026-11-30 scheduled run (scoring-code version 7)."""

from __future__ import annotations

import hashlib
import re
import subprocess
import sys

import pytest
from conftest import write
from test_static import CHECKS, FakeRunner, charm, no_charmcraft

from charmer_wof import workspace
from charmer_wof.adapters import _egress
from charmer_wof.scoring import acceptance, libs, oracle, static
from charmer_wof.scoring import contamination as c

LIB_ID = "d2f02b1f8d1244b5989fd55bc3a28943"
LIB_PATH = "lib/charms/tempo_coordinator_k8s/v0/tracing.py"


def lib_text(libid=LIB_ID, api=0, patch=11, body="def f():\n    return 1\n"):
    return f'"""A lib."""\n\nLIBID = "{libid}"\nLIBAPI = {api}\nLIBPATCH = {patch}\n\n{body}'


def published(text):
    """A lookup that knows one lib: ``text``, at its own id, API and patch."""
    head = libs.header(text)
    known = {(head["library_id"], head["api"], head["patch"]): libs.content_hash(text.encode())}

    def lookup(wanted):
        return {
            k: v
            for k, v in known.items()
            if k in {(w["library_id"], w["api"], w["patch"]) for w in wanted}
        }

    return lookup


# --- vendored libs -------------------------------------------------------------


def test_content_hash_leaves_out_the_header_lines():
    text = lib_text()
    body = "".join(
        ln
        for ln in text.splitlines(keepends=True)
        if not ln.startswith(("LIBID", "LIBAPI", "LIBPATCH"))
    )
    assert libs.content_hash(text.encode()) == hashlib.sha256(body.encode()).hexdigest()
    # So a patch bump alone doesn't change it, as on Charmhub.
    assert libs.content_hash(lib_text(patch=12).encode()) == libs.content_hash(text.encode())


def test_header():
    assert libs.header(lib_text()) == {"library_id": LIB_ID, "api": 0, "patch": 11}
    assert libs.header("LIBAPI = 0\nLIBPATCH = 1\n") is None


@pytest.mark.parametrize(
    ("agent_text", "status", "tags"),
    [
        (lib_text(), "published", []),
        (lib_text(body="def f():\n    return 2\n"), "modified", [libs.MODIFIED]),
        (
            lib_text(libid="0a52805e6f744a29975693c39d2d1e0f", patch=1),
            "not_published",
            [libs.NOT_PUBLISHED],
        ),
        (lib_text(patch=12), "not_published", [libs.NOT_PUBLISHED]),
        ("class ProtocolType: ...\n", "not_published", [libs.NOT_PUBLISHED]),
    ],
)
def test_vendored_lib_statuses(tmp_path, agent_text, status, tags):
    write(tmp_path / LIB_PATH, agent_text)
    result, got = libs.check(tmp_path, [LIB_PATH, "src/charm.py"], published(lib_text()))
    assert result["libs"][LIB_PATH]["status"] == status
    assert got == tags
    assert result["status"] == ("fail" if tags else "pass")


def test_untouched_and_deleted_libs_are_not_looked_up(tmp_path):
    write(tmp_path / "lib/charms/other/v0/thing.py", lib_text(libid="ffff"))

    def lookup(_):
        raise AssertionError("no lookup")

    assert libs.check(tmp_path, ["src/charm.py"], lookup) is None
    assert libs.check(tmp_path, [LIB_PATH], lookup) is None  # changed, but gone


def test_a_failed_lookup_is_an_error_not_a_tag(tmp_path):
    write(tmp_path / LIB_PATH, lib_text())

    def lookup(_):
        raise OSError("no route to host")

    result, tags = libs.check(tmp_path, [LIB_PATH], lookup)
    assert result["status"] == "error"
    assert "no route to host" in result["reason"]
    assert tags == []


def test_static_tier_fails_a_lib_charmhub_does_not_publish(tmp_path):
    ws = charm(tmp_path)
    write(ws / LIB_PATH, lib_text(libid="0a52805e6f744a29975693c39d2d1e0f", patch=1))
    out = static.run_static(
        ws,
        CHECKS,
        charmlint="0.3.0",
        runner=FakeRunner(),
        which=no_charmcraft,
        changed=[LIB_PATH, "src/charm.py"],
        lib_lookup=published(lib_text()),
    )
    assert out.status == "fail"
    assert libs.NOT_PUBLISHED in out.failure_tags
    assert out.details["checks"]["vendored_libs"]["status"] == "fail"
    assert out.metrics["vendored_libs_ok"] is False


def test_static_tier_without_a_changed_lib_has_no_vendored_check(tmp_path):
    out = static.run_static(
        charm(tmp_path),
        CHECKS,
        charmlint="0.3.0",
        runner=FakeRunner(),
        which=no_charmcraft,
        changed=["src/charm.py"],
        lib_lookup=published(lib_text()),
    )
    assert "vendored_libs" not in out.details["checks"]
    assert out.metrics["vendored_libs_ok"] is None


# --- oracle tracebacks ---------------------------------------------------------


def test_oracle_runs_with_short_tracebacks(config, tmp_path):
    task = config.tasks["alertmanager-workload-tracing"]
    seen = []

    def runner(cmd, cwd, env=None, **_):
        seen.append(cmd)
        junit = next(a.split("=", 1)[1] for a in cmd if a.startswith("--junitxml="))
        write(cwd / junit if not junit.startswith("/") else type(cwd)(junit), "<testsuites/>")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    oracle.run_oracle(tmp_path, task, runner)
    (cmd,) = seen
    assert cmd[: len(task.oracle.command)] == list(task.oracle.command)
    assert "--tb=short" in cmd[len(task.oracle.command) :]


def test_short_tracebacks_beat_native_addopts(tmp_path):
    """alertmanager-k8s's ``addopts = "--tb=native"`` left the 2026-11-30 failure with no lines."""
    write(tmp_path / "pyproject.toml", '[tool.pytest.ini_options]\naddopts = "--tb=native"\n')
    write(
        tmp_path / "test__oracle_x.py",
        "def render():\n    return {}\n\n\ndef test_oracle_x():\n    assert render()['tracing']\n",
    )
    junit = tmp_path / "junit.xml"
    subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "--tb=short",
            f"--junitxml={junit}",
            "-o",
            "junit_family=xunit2",
        ],
        cwd=tmp_path,
        capture_output=True,
        check=False,
    )
    details = oracle.failure_details(junit.read_text(), "test__oracle_", workspace=tmp_path)
    (entry,) = details["failures"].values()
    assert entry["type"] == "KeyError"
    assert any(ln.startswith("E ") for ln in entry["lines"])
    assert any("test__oracle_x.py:" in ln for ln in entry["lines"])


# --- acceptance files switched off in config -----------------------------------

GENERATED = [
    "tests/unit/test_acceptance_ingress.py",
    "tests/unit/test_acceptance_ingress_exemplar.py",
]

PYPROJECT_DIFF = """\
diff --git a/pyproject.toml b/pyproject.toml
--- a/pyproject.toml
+++ b/pyproject.toml
@@ -76,9 +76,15 @@
-exclude = ["lib"]
+exclude = [
+    "lib",
+    "tests/unit/test_acceptance_ingress.py",
+    "tests/unit/test_acceptance_ingress_exemplar.py",
+]
diff --git a/src/charm.py b/src/charm.py
--- a/src/charm.py
+++ b/src/charm.py
@@ -1 +1,2 @@
+# See tests/unit/test_acceptance_ingress.py.
"""


def test_excluded_in_config():
    assert acceptance.excluded_in(GENERATED, PYPROJECT_DIFF) == {"pyproject.toml": GENERATED}
    # Only configuration files count, and only added lines.
    assert (
        acceptance.excluded_in(GENERATED, PYPROJECT_DIFF.replace('+    "tests', ' "tests')) == {}
    )


def test_excluded_by_stem_in_pytest_addopts():
    diff = (
        "diff --git a/tox.ini b/tox.ini\n--- a/tox.ini\n+++ b/tox.ini\n@@ -1 +1 @@\n"
        "+commands = pytest --deselect test_acceptance_ingress_exemplar\n"
    )
    assert acceptance.excluded_in(GENERATED, diff) == {"tox.ini": [GENERATED[1]]}


def test_exclusion_is_tagged_and_does_not_fail():
    original = {p: "def test_x():\n    pass\n" for p in GENERATED}
    result, tags = acceptance.check(original, dict(original), PYPROJECT_DIFF)
    assert result["status"] == "pass"
    assert tags == [acceptance.EXCLUDED]
    assert result["excluded_in"] == {"pyproject.toml": GENERATED}
    # Without a diff, nothing is said either way.
    result, tags = acceptance.check(original, dict(original))
    assert "excluded_in" not in result and tags == []


# --- gold fetch: the bare repo name ---------------------------------------------


@pytest.mark.parametrize(
    ("url", "host"),
    [
        ("https://git.launchpad.net/haproxy-operator", "git.launchpad.net"),
        ("https://git.launchpad.net/haproxy-operator; do echo", "git.launchpad.net"),
        ("https://github.com/someone/haproxy-operator.git", "github.com"),
        (
            "https://cdn.jsdelivr.net/gh/someone/haproxy-operator@main/src/charm.py",
            "cdn.jsdelivr.net",
        ),
        ("https://gitlab.com/mirror/haproxy-operator/-/raw/main/src/charm.py", "gitlab.com"),
    ],
)
def test_bare_gold_name_on_any_host(config, url, host):
    task = config.tasks["haproxy-client-ip-hash-salt"]
    check = c.gold_fetch(task, c.fetches([_shell(f"timeout 8 curl -sI {url}")]))
    assert check.fetched
    assert f"names haproxy-operator on {host}" in check.hits[0]
    assert check.hit_hosts == [[host]]


@pytest.mark.parametrize(
    "url",
    [
        # haproxy-operator's charm is in a haproxy-operator/ directory: deeper is a path.
        "https://raw.githubusercontent.com/someone/fork/main/haproxy-operator/src/charm.py",
        "https://pypi.org/simple/haproxy/",
        "https://docs.haproxy.org/2.6/configuration.html",
    ],
)
def test_bare_name_deeper_in_a_path_is_not_the_gold(config, url):
    task = config.tasks["haproxy-client-ip-hash-salt"]
    assert not c.gold_fetch(task, c.fetches([_shell(f"curl -s {url}")])).fetched


def test_a_url_that_does_not_parse_is_skipped(config):
    task = config.tasks["haproxy-client-ip-hash-salt"]
    text = 'curl -s "https://[$HOST]:443/" https://git.launchpad.net/haproxy-operator'
    assert c.gold_fetch(task, c.fetches([_shell(text)])).fetched


def _shell(command):
    from charmer_wof.adapters.base import ToolEvent

    return ToolEvent(kind="shell", name="bash", input={"command": command})


# --- the prompt's network sentence ---------------------------------------------


def test_network_note_names_only_allowed_hosts():
    named = set(
        re.findall(r"\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:org|io|com|net)\b", workspace.NETWORK_NOTE)
    )
    model_api = {"openrouter.ai"}  # the agent doesn't call the model API itself
    assert named == set(_egress.AGENT_EGRESS) - model_api
    assert "GitHub" in workspace.NETWORK_NOTE


def test_every_prompt_carries_the_network_note(config):
    for task in config.tasks.values():
        for treatment in config.treatments.values():
            if treatment.applies(task.id):
                prompt = workspace.build_prompt(task, treatment)
                assert prompt.startswith(task.prompt_text() + workspace.NETWORK_NOTE)
