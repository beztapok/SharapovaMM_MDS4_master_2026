"""Phase 4 Sprint 5 — taxonomy clustering precision benchmark.

Feeds the 20-group golden fixture through ``cluster_unknown_entities``
with the REAL e5 encoder (no stubs) and reports precision against the
expected canonical for each group.

Marked ``slow`` because loading the e5-large weight is ~5s on first call;
the benchmark is part of the standard `make test-agent` run since it
finishes in <10s with the model warm.

Target per spec §NFR-3: ≥ 80% (≥ 16 / 20 groups).

Spec ref: specs/phase-4-corpus-lifecycle/spec.md §FR-10, NFR-3.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from vetdoc_agent.core.taxonomy_clustering import (
    ClusterMember,
    cluster_unknown_entities,
)

FIXTURE = Path(__file__).parent.parent / "fixtures" / "taxonomy_mining_golden.json"
PRECISION_TARGET: float = 0.80


def _load_groups() -> list[dict]:
    with FIXTURE.open() as f:
        data = json.load(f)
    return data["groups"]


@pytest.mark.slow
def test_clustering_precision_on_msk_cardio_fixture():
    """Each group must end up as ONE cluster whose member set includes the
    expected canonical value + at least one other variant.

    Precision = groups_clustered_correctly / groups_total. Target ≥ 0.80.
    """
    groups = _load_groups()
    correct = 0
    total_expected = len(groups)
    failures: list[str] = []

    for group in groups:
        kind = group["kind"]
        raw_values = group["raw_values"]
        expected = group["expected_canonical"]
        members = [
            ClusterMember(value=v, count=1, sample_chunk_ids=[])
            for v in raw_values
        ]
        clusters = cluster_unknown_entities(members, kind=kind)
        if not clusters:
            failures.append(
                f"{kind}/{expected!r}: no cluster returned (members={raw_values})",
            )
            continue
        # Find the cluster that includes the expected canonical value.
        match = None
        for c in clusters:
            cluster_values_lower = {m.value.lower() for m in c.members}
            if expected.lower() in cluster_values_lower:
                match = c
                break
        if match is None:
            failures.append(
                f"{kind}/{expected!r}: expected value not in any returned cluster",
            )
            continue
        overlap = sum(
            1 for raw in raw_values
            if raw.lower() in {m.value.lower() for m in match.members}
        )
        if overlap < 2:
            failures.append(
                f"{kind}/{expected!r}: only {overlap}/{len(raw_values)} variants "
                f"clustered (got {sorted(m.value for m in match.members)})",
            )
            continue
        correct += 1

    precision = correct / total_expected
    print(
        f"\n  Precision: {correct}/{total_expected} = {precision:.0%}"
        f" (target >= {PRECISION_TARGET:.0%})",
    )
    if failures:
        for f in failures:
            print(f"  - {f}")
    assert precision >= PRECISION_TARGET, (
        f"Clustering precision {precision:.0%} below target {PRECISION_TARGET:.0%}. "
        f"Failures: {failures}"
    )
