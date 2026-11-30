"""Are the charm libs the agent vendored the ones Charmhub publishes? (2026-11-30)

The 2026-11-30 scheduled run's ``alertmanager-workload-tracing`` / omp /
GLM-5.3 agent decided it had no network, wrote its own
``charms.tempo_coordinator_k8s.v0.tracing`` (an invented ``LIBID`` and wire
format), and wrote its tests against that. Static passed it; only the oracle,
which happens to cross the lib's wire format, caught it.

This is the static tier's ``vendored_libs`` sub-check. For every file under
``lib/charms/<owner>/v<N>/`` that the agent added or changed, it reads
``LIBID``, ``LIBAPI`` and ``LIBPATCH`` and asks Charmhub for that library at
that API and patch (one ``POST /v1/charm/libraries/bulk``). Charmhub's ``hash``
is the SHA-256 of the file without its ``LIBID``, ``LIBAPI`` and ``LIBPATCH``
lines (checked against ``tempo_coordinator_k8s.v0.tracing`` patch 11), so the
same digest is computed locally. Each lib is one of:

- ``published``: Charmhub has that id, API and patch, and the content matches;
- ``modified``: Charmhub has it, and the content differs (tag
  ``charm-lib-modified``);
- ``not_published``: Charmhub has no such id, API and patch, or the file has
  no readable ``LIBID``/``LIBAPI``/``LIBPATCH`` (tag
  ``charm-lib-not-published``).

Either tag fails the sub-check. A lib the agent didn't touch isn't looked at,
and a deleted one isn't either. A Charmhub lookup that fails is an ``error``
with no tag, so a network problem never looks like the agent's fault. The
diff stored in a record leaves ``lib/`` out, so this can't be replayed by
``wof rescore``; the per-lib results are kept in the record instead.
"""

from __future__ import annotations

import hashlib
import json
import pathlib
import re
import urllib.request
from collections.abc import Callable, Sequence
from typing import Any

BULK_URL = "https://api.charmhub.io/v1/charm/libraries/bulk"
TIMEOUT = 30

NOT_PUBLISHED = "charm-lib-not-published"
MODIFIED = "charm-lib-modified"

_LIB_PATH = re.compile(r"^lib/charms/[^/]+/v\d+/[^/]+\.py$")
_HEADER = re.compile(rb"^(LIBID|LIBAPI|LIBPATCH)\b")
_VALUE = {
    "LIBID": re.compile(r"""^LIBID\s*=\s*["']([0-9a-f]+)["']""", re.MULTILINE),
    "LIBAPI": re.compile(r"^LIBAPI\s*=\s*(\d+)", re.MULTILINE),
    "LIBPATCH": re.compile(r"^LIBPATCH\s*=\s*(\d+)", re.MULTILINE),
}

# (wanted) -> {(library-id, api, patch): hash}; raises OSError/ValueError on failure.
Lookup = Callable[[Sequence[dict[str, Any]]], dict[tuple[str, int, int], str]]


def lib_paths(changed: Sequence[str]) -> list[str]:
    return sorted(p for p in changed if _LIB_PATH.match(p))


def content_hash(data: bytes) -> str:
    """Charmhub's library hash: SHA-256 of the file without its LIBID/LIBAPI/LIBPATCH lines."""
    h = hashlib.sha256()
    for line in data.splitlines(keepends=True):
        if not _HEADER.match(line):
            h.update(line)
    return h.hexdigest()


def header(text: str) -> dict[str, Any] | None:
    found = {}
    for key, rx in _VALUE.items():
        m = rx.search(text)
        if m is None:
            return None
        found[key] = m.group(1)
    return {
        "library_id": found["LIBID"],
        "api": int(found["LIBAPI"]),
        "patch": int(found["LIBPATCH"]),
    }


def charmhub_lookup(wanted: Sequence[dict[str, Any]]) -> dict[tuple[str, int, int], str]:
    body = json.dumps(
        [{"library-id": w["library_id"], "api": w["api"], "patch": w["patch"]} for w in wanted]
    ).encode()
    req = urllib.request.Request(
        BULK_URL, data=body, headers={"Content-Type": "application/json"}, method="POST"
    )
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        data = json.load(resp)
    if not isinstance(data, dict) or not isinstance(data.get("libraries"), list):
        raise ValueError("Charmhub's reply has no libraries list")
    return {
        (lib["library-id"], int(lib["api"]), int(lib["patch"])): lib["hash"]
        for lib in data["libraries"]
        if isinstance(lib, dict)
    }


def check(
    workspace: pathlib.Path, changed: Sequence[str], lookup: Lookup = charmhub_lookup
) -> tuple[dict[str, Any], list[str]] | None:
    """The ``vendored_libs`` sub-check and its tags; None when no lib was added or changed."""
    paths = [p for p in lib_paths(changed) if (workspace / p).is_file()]
    if not paths:
        return None
    libs: dict[str, dict[str, Any]] = {}
    wanted = []
    for rel in paths:
        data = (workspace / rel).read_bytes()
        head = header(data.decode("utf-8", errors="replace"))
        libs[rel] = {**(head or {}), "hash": content_hash(data)}
        if head is None:
            libs[rel]["status"] = "not_published"
            libs[rel]["reason"] = "no LIBID, LIBAPI and LIBPATCH"
        else:
            wanted.append(head)
    if wanted:
        try:
            published = lookup(wanted)
        except (OSError, ValueError, KeyError, TypeError) as e:
            return {
                "status": "error",
                "reason": f"Charmhub lookup failed: {e}",
                "libs": libs,
            }, []
        for entry in libs.values():
            if "status" in entry:
                continue
            key = (entry["library_id"], entry["api"], entry["patch"])
            if key not in published:
                entry["status"] = "not_published"
            elif published[key] != entry["hash"]:
                entry["status"] = "modified"
            else:
                entry["status"] = "published"
    statuses = {e["status"] for e in libs.values()}
    tags = []
    if "not_published" in statuses:
        tags.append(NOT_PUBLISHED)
    if "modified" in statuses:
        tags.append(MODIFIED)
    return {"status": "fail" if tags else "pass", "reason": None, "libs": libs}, tags
