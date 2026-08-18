"""Reference implementation of the WAL-1 visibility rules.

Resolves transaction outcomes recursively with memoisation, then makes a single
pass over the write records selecting a winner per key. Structured deliberately
differently from ``solution/solve.py``, which resolves outcomes iteratively and
selects winners by sorting; the two are written independently and must agree.

Sections cited in comments refer to ``spec/wal_spec.md``.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from walkit.reader import (  # noqa: E402
    OP_ABORT, OP_COMMIT, OP_DELETE, OP_PUT, canonical_digest, read_log,
)

COMMITTED = "committed"
ABORTED = "aborted"
IN_FLIGHT = "in-flight"


def own_outcomes(records):
    """Section 2: last COMMIT/ABORT per txid decides its own outcome."""
    outcome = {}
    decided_at = {}
    for rec in records:
        if rec.op == OP_COMMIT:
            outcome[rec.txid] = COMMITTED
            decided_at[rec.txid] = rec.lsn
        elif rec.op == OP_ABORT:
            outcome[rec.txid] = ABORTED
            decided_at[rec.txid] = rec.lsn
    return outcome, decided_at


def parent_of(records):
    """Every record for a txid carries the same parent; take the first seen."""
    parents = {}
    for rec in records:
        if rec.txid not in parents:
            parents[rec.txid] = rec.parent_txid
    return parents


def resolve(txid, outcome, decided_at, parents, memo):
    """Section 2.1: is this transaction retained, walking the parent chain?"""
    if txid in memo:
        return memo[txid]
    memo[txid] = False  # cycles are excluded by the spec; fail closed anyway

    if outcome.get(txid, IN_FLIGHT) != COMMITTED:
        memo[txid] = False
        return False

    parent = parents.get(txid, 0)
    if parent == 0:
        memo[txid] = True
        return True

    parent_outcome = outcome.get(parent, IN_FLIGHT)
    if parent_outcome == COMMITTED:
        result = resolve(parent, outcome, decided_at, parents, memo)
    elif parent_outcome == ABORTED:
        result = decided_at[txid] < decided_at[parent]
    else:
        result = False

    memo[txid] = result
    return result


def visible_transactions(records, snapshot_lsn):
    """Sections 2.1 to 3: txid -> effective commit LSN, for visible txns only."""
    outcome, decided_at = own_outcomes(records)
    parents = parent_of(records)
    memo = {}

    visible = {}
    for txid in outcome:
        if not resolve(txid, outcome, decided_at, parents, memo):
            continue
        effective_lsn = decided_at[txid]
        if effective_lsn <= snapshot_lsn:
            visible[txid] = effective_lsn
    return visible


def reconstruct(records, snapshot_lsn):
    """Section 4: pick a winning write per key and build the state map."""
    visible = visible_transactions(records, snapshot_lsn)

    best = {}
    for rec in records:
        if rec.op not in (OP_PUT, OP_DELETE):
            continue
        if rec.txid not in visible:
            continue
        rank = (visible[rec.txid], rec.txid, rec.lsn)
        if rec.key not in best or rank > best[rec.key][0]:
            best[rec.key] = (rank, rec)

    state = {}
    for key, (_, rec) in best.items():
        if rec.op == OP_PUT:
            state[key] = rec.value
    return state


def answer_for(path):
    snapshot_lsn, records = read_log(path)
    intact = [rec for rec in records if not rec.torn]  # section 1.4
    return canonical_digest(reconstruct(intact, snapshot_lsn))


def main(argv):
    if len(argv) != 3:
        sys.stderr.write("usage: wal_ref.py <wal.bin> <answer.txt>\n")
        return 2
    with open(argv[2], "w") as fh:
        fh.write(answer_for(argv[1]) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
