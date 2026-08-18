"""Reference solution: reconstruct WAL-1 snapshot state and emit the digest.

Written independently of ``tests/reference/wal_ref.py`` and structured
differently on purpose. Where the reference resolves transaction retention with
memoised recursion and picks per-key winners by scanning and comparing, this
implementation resolves retention iteratively with an explicit stack and picks
winners by sorting every visible write and letting later entries overwrite
earlier ones. If both land on the same digest for every log, the rules in
``/app/spec/wal_spec.md`` have been read the same way twice.
"""

import sys

sys.path.insert(0, "/app")

from walkit.reader import (  # noqa: E402
    OP_ABORT, OP_COMMIT, OP_DELETE, OP_PUT, canonical_digest, read_log,
)


def transaction_table(records):
    """Per txid: (outcome, lsn_of_that_decision, parent_txid).

    Outcome is 'C' committed, 'A' aborted, or absent for in-flight. The last
    COMMIT/ABORT in record order wins (spec 2).
    """
    parent = {}
    decision = {}
    for rec in records:
        parent.setdefault(rec.txid, rec.parent_txid)
        if rec.op == OP_COMMIT:
            decision[rec.txid] = ("C", rec.lsn)
        elif rec.op == OP_ABORT:
            decision[rec.txid] = ("A", rec.lsn)
    return parent, decision


def retained(txid, parent, decision):
    """Spec 2.1, walked iteratively: push the chain, then unwind it."""
    chain = []
    current = txid
    verdict = None

    while verdict is None:
        state = decision.get(current)
        if state is None or state[0] == "A":
            verdict = False
            break
        up = parent.get(current, 0)
        if up == 0:
            verdict = True
            break
        up_state = decision.get(up)
        if up_state is None:
            verdict = False
            break
        if up_state[0] == "A":
            # Parent aborted: this link is decided here and the chain above it
            # is never consulted (spec 2.1, unconventional rule 1).
            verdict = state[1] < up_state[1]
            break
        if current in chain:
            verdict = False
            break
        chain.append(current)
        current = up

    return verdict


def visible(records, snapshot_lsn):
    """txid -> effective commit LSN, restricted to visible transactions."""
    parent, decision = transaction_table(records)
    out = {}
    for txid, (kind, lsn) in decision.items():
        if kind != "C":
            continue
        if lsn > snapshot_lsn:  # spec 3: only the commit LSN is compared
            continue
        if retained(txid, parent, decision):
            out[txid] = lsn  # spec 2.2: own commit LSN, never the parent's
    return out


def reconstruct(records, snapshot_lsn):
    """Spec 4, by sorting: weakest write first, so the last survivor wins."""
    seen = visible(records, snapshot_lsn)

    writes = []
    for position, rec in enumerate(records):
        if rec.op in (OP_PUT, OP_DELETE) and rec.txid in seen:
            writes.append((seen[rec.txid], rec.txid, position, rec))
    writes.sort(key=lambda item: (item[0], item[1], item[2]))

    winner = {}
    for _, _, _, rec in writes:
        winner[rec.key] = rec

    return {key: rec.value for key, rec in winner.items() if rec.op == OP_PUT}


def main(argv):
    if len(argv) != 3:
        sys.stderr.write("usage: reconstruct.py <wal.bin> <answer.txt>\n")
        return 2
    snapshot_lsn, records = read_log(argv[1])
    intact = [rec for rec in records if not rec.torn]  # spec 1.4
    with open(argv[2], "w") as fh:
        fh.write(canonical_digest(reconstruct(intact, snapshot_lsn)) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
