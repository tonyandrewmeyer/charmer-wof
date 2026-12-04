"""Re-running a cell once when the model provider failed (decided 2026-12-03).

The first monthly anchor run's ``hedgedoc-ingress/pi/deepseek-v4-pro/none/0``
stopped at turn 16 when Together dropped the stream: process ``error``, reason
"Upstream error from Together: Stream error: h2 protocol error: error reading a
body from connection", and static and oracle failures that came from the run
stopping, not from the model's work. pi's own auto-retry didn't fire (its
pattern list has nothing that matches that text). So ``wof agent`` now runs a
cell once more, on a fresh copy of the prepared workspace, when the first
attempt ends in a provider error, and both records are kept: the first with
``retried`` set, the second with ``retry_of`` naming the first's ``run_id``.

What counts is deliberately narrow, and is decided from what each adapter
actually records (``AdapterResult.exit_reason`` and ``error``, which become the
process tier's ``exit_reason`` and ``reason``):

- **pi and omp** put the assistant message's ``errorMessage`` in ``error``
  (``"; "``-joined). That is the provider's or OpenRouter's text: OpenRouter's
  "Upstream error from <provider>: ..." and "Provider returned error", a stream
  that broke ("Stream error", "error reading a body from connection", "other
  side closed", "terminated"), a dropped connection, or a 5xx status.
- **OpenCode** (2.2.6) classifies the error itself and the adapter records it
  as ``"<type>: <message>"``. ``provider.internal`` (OpenCode's
  ``ProviderInternal``: a 5xx or a response that ended part-way, after its own
  retries) and ``provider.transport`` (the connection or the stream failed)
  count; so does the legacy ``provider.error`` (an ``APIError``) when its
  message is one of the texts above. Every other type (``provider.no-route``,
  ``provider.rate-limit``, ``provider.quota``, ``provider.auth``,
  ``provider.timeout``, ``provider.invalid-output``, ...) doesn't.

What never counts: a cap (``turn_cap``, ``time_cap``, ``cost_cap``; the
adapter stopped the agent, so ``exit_reason`` isn't ``error``), the harness
exiting non-zero with no provider message (the adapters' ``"<harness> exited
N: <stderr>"`` fallback, which is also what a late isolation failure looks
like; an early one raises before there is a result), OpenCode making no
request, the agent's own tool errors (counted in ``tool_errors``, never in
``error``), rate limits, quotas, credit and billing errors, and timeouts.
"""

from __future__ import annotations

import re

# Text from the provider or OpenRouter that means the request failed upstream.
_PROVIDER_TEXT = re.compile(
    "|".join(
        [
            # OpenRouter's wrapper for an error from the provider it routed to.
            r"upstream error from ",
            r"provider returned (?:an )?error",
            # A response stream that broke part-way.
            r"stream error",
            r"error reading a body from connection",
            r"stream was interrupted",
            r"http/?2 stream failed",
            r"upstream_stream_read_error",
            r"response ended unexpectedly",
            r"other side closed",
            r"socket hang up",
            r"connection (?:error|reset|lost|closed)",
            r"econnreset",
            r"fetch failed",
            r"^terminated$",
            # A 5xx from OpenRouter or the provider, as a status on its own.
            r"(?<![a-z0-9.])(?:500|502|503|504|520|522|524|529)(?![a-z0-9])",
            r"bad gateway",
            r"service (?:is )?(?:temporarily )?unavailable",
            r"internal server error",
            r"overloaded",
        ]
    ),
    re.IGNORECASE,
)

# Errors that a second attempt wouldn't fix, or that aren't the provider failing.
_NOT_PROVIDER_TEXT = re.compile(
    "|".join(
        [
            r"rate.?limit",
            r"too many requests",
            r"(?<![a-z0-9.])(?:401|402|403|404|429)(?![a-z0-9])",
            r"insufficient (?:credits|quota|balance)",
            r"quota",
            r"billing",
            r"budget",
            r"deadline exceeded",
            r"timed? ?out",
        ]
    ),
    re.IGNORECASE,
)

# OpenCode's error types (``ErrorType`` in OpenCode 2.2.6) that are the provider failing.
OPENCODE_PROVIDER_TYPES = ("provider.internal", "provider.transport")
_OPENCODE_TEXT_TYPES = ("provider.error",)
_OPENCODE_PART = re.compile(r"^([a-z]+(?:\.[a-z-]+)+|error|unknown|aborted): ?(.*)$", re.DOTALL)
_OPENCODE_NEUTRAL = ("step finished with an error",)


def _is_fallback(harness: str, error: str) -> bool:
    """The adapters' own text when the harness failed without a model error."""
    return error.startswith(f"{harness} exited ") or error == "opencode made no model request"


def _provider_text(text: str) -> bool:
    return bool(_PROVIDER_TEXT.search(text)) and not _NOT_PROVIDER_TEXT.search(text)


def _opencode(error: str) -> bool:
    parts = [p.strip() for p in error.split("; ") if p.strip()]
    parts = [p for p in parts if p not in _OPENCODE_NEUTRAL]
    if not parts:
        return False
    for part in parts:
        m = _OPENCODE_PART.match(part)
        if m is None:
            return False
        kind, message = m.groups()
        if kind in OPENCODE_PROVIDER_TYPES:
            if _NOT_PROVIDER_TEXT.search(message):
                return False
            continue
        if kind in _OPENCODE_TEXT_TYPES and _provider_text(message):
            continue
        return False
    return True


def is_provider_error(harness: str, exit_reason: str, error: str | None) -> bool:
    """Whether a run ended because the model provider failed (see the module docstring).

    Takes the harness name, the exit reason and the error text, which an
    ``AdapterResult`` (``exit_reason``, ``error``) and a stored record
    (``tiers.process.exit_reason``, ``tiers.process.reason``) both have.
    """
    if exit_reason != "error" or not error:
        return False
    error = error.strip()
    if _is_fallback(harness, error):
        return False
    if harness == "opencode":
        return _opencode(error)
    return _provider_text(error)
