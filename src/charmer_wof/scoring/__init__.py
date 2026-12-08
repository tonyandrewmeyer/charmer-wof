"""The scoring ladder (PLAN §4): static, hidden oracle, live, judge, process.

Every run goes all the way up: the earlier tiers are diagnostics, not gates.

``SCORING_CODE_VERSION`` is part of the ``series`` key (PLAN §1.1). Bump it
whenever a change here could move a score, tag or metric for the same agent
output; don't bump it for refactors that can't.
"""

SCORING_CODE_VERSION = "8"
"""2 (2026-11-16): the key-oracle-test-failed, no-edits and only-vendored-libs-changed tags.
3 (2026-11-19): pack (``scoring.pack``): the static tier fails, and is tagged
``pack-build-failed``, when ``charmcraft pack`` fails, where version 2 always
recorded pack ``not_run``.
4 (2026-11-21): pack builds from a fresh git repository, so a charm whose
``override-build`` runs git (alertmanager-k8s) can pack; version 3 failed
those with "not a git repository" whatever the agent wrote.
5 (2026-11-21): ``gold-fetch-refused`` in place of ``gold-fetched`` when the
agent's egress proxy refused every host the gold-naming fetches name.
6 (2026-11-26, after the first scheduled run): the gold-copy check drops the
lines of tests-target's generated acceptance files from both sides (a reused
acceptance test was tagged ``gold-copied``); charmlint is baselined against
the gold (a finding the gold also has isn't a ``lint-regression``); the
``acceptance_tests`` sub-check (an edit to a visible acceptance file fails
static, a reformat is tagged); and the oracle's failure output in
``tiers.oracle.details``.
7 (2026-11-30, after the second scheduled run): the ``vendored_libs`` sub-check
(``charm-lib-not-published``, ``charm-lib-modified``: a lib the agent added or
changed isn't the one Charmhub publishes); ``acceptance-tests-excluded``; the
gold-fetch check also matches the gold repo's bare name in a URL on any host;
the oracle runs with ``--tb=short`` so its failure output has lines whatever
the charm's ``addopts`` say. The same version starts the prompt's network
sentence (``workspace.NETWORK_NOTE``; every task's version went up with it),
so the new series doesn't mix the two prompts.
8 (2026-12-08, after the third scheduled run): the ``output-truncated`` and
``tool-calls-as-text`` process tags (``process.response_tags``). In that run,
one pi cell recorded ``completed`` after a response stopped at the output
limit, and another ended on a final message that wrote its tool calls as
text in the model's own syntax, so nothing ran; both read as ordinary
finishes."""


def scoring_code_version(charmlint: str) -> str:
    """The version recorded in a run: this code plus the static tier's pinned tools."""
    return f"{SCORING_CODE_VERSION}+charmlint-{charmlint}"
