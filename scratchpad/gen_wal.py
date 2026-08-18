"""Regenerate the WAL-1 fixtures, byte for byte.

    python3 scratchpad/gen_wal.py

Writes the shipped log to ``task/environment/data/wal.bin`` and the held-out logs
to ``task/tests/logs/``. Everything here is deterministic: the bulk traffic is
drawn from a seeded PRNG and the trap section is written out by hand, so running
this twice produces identical files.

The trap section exists because a fixture that merely *looks* like a workload
proves nothing. Each block below is placed so that exactly one plausible
misreading of the spec changes the answer, and ``scratchpad/calibrate.py`` fails
if any of them stops biting.
"""

import os
import random
import struct
import sys
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SHIPPED = os.path.join(ROOT, "task", "environment", "data", "wal.bin")
HELD_OUT_DIR = os.path.join(ROOT, "task", "tests", "logs")

OP_BEGIN, OP_COMMIT, OP_ABORT, OP_PUT, OP_DELETE = range(5)

_HEADER = struct.Struct("<4sHHIQI")
_RECORD_FIXED = struct.Struct("<QIIBBH")


class Builder(object):
    """Accumulates records. ``torn=True`` corrupts the CRC of that record."""

    def __init__(self):
        self.records = []

    def add(self, lsn, txid, op, key=b"", value=b"", parent=0, torn=False):
        self.records.append((lsn, txid, parent, op, key, value, torn))

    def encode(self, snapshot_lsn):
        body = bytearray()
        for lsn, txid, parent, op, key, value, torn in self.records:
            fixed = _RECORD_FIXED.pack(lsn, txid, parent, op, len(key), len(value))
            blob = fixed + key + value
            crc = zlib.crc32(blob) & 0xFFFFFFFF
            if torn:
                # Flip a bit in the stored CRC. Framing stays valid, so a parser
                # that trusts key_len/value_len walks past it cleanly (spec 1.4).
                crc ^= 0x00000001
            body += blob + struct.pack("<I", crc)

        head = struct.pack("<4sHHIQ", b"WAL1", 1, 0, len(self.records), snapshot_lsn)
        return head + struct.pack("<I", zlib.crc32(head) & 0xFFFFFFFF) + bytes(body)


def k(name):
    return name.encode("ascii")


def build_traps(b, lsn):
    """Hand-authored blocks, one per decision the spec makes non-obviously."""

    # --- Subtransaction committed BEFORE its parent aborted: retained (rule 1).
    # A PostgreSQL-faithful reader discards tx 9 and leaves sub_early absent.
    b.add(lsn, 7, OP_BEGIN); lsn += 1
    b.add(lsn, 7, OP_PUT, k("sub_early"), b"\x01", parent=0); lsn += 1
    b.add(lsn, 9, OP_PUT, k("sub_early"), b"\x02", parent=7); lsn += 1
    b.add(lsn, 9, OP_COMMIT, parent=7); lsn += 1
    b.add(lsn, 7, OP_ABORT); lsn += 1

    # --- Subtransaction committed AFTER its parent aborted: discarded.
    # The boundary case. A reader that keeps every committed subtransaction
    # regardless of ordering leaves sub_late present.
    b.add(lsn, 11, OP_PUT, k("sub_late"), b"\x03", parent=0); lsn += 1
    b.add(lsn, 13, OP_PUT, k("sub_late"), b"\x04", parent=11); lsn += 1
    b.add(lsn, 11, OP_ABORT); lsn += 1
    b.add(lsn, 13, OP_COMMIT, parent=11); lsn += 1

    # --- Three-level nesting: grandchild retained through a committed parent.
    b.add(lsn, 15, OP_PUT, k("deep"), b"\x05", parent=0); lsn += 1
    b.add(lsn, 17, OP_PUT, k("deep"), b"\x06", parent=15); lsn += 1
    b.add(lsn, 19, OP_PUT, k("deep"), b"\x07", parent=17); lsn += 1
    b.add(lsn, 19, OP_COMMIT, parent=17); lsn += 1
    b.add(lsn, 17, OP_COMMIT, parent=15); lsn += 1
    b.add(lsn, 15, OP_COMMIT); lsn += 1

    # --- Group commit tie #1: the lower txid wrote FIRST.
    # correct (descending txid)  -> 34 wins, 0xaa
    # ascending txid             -> 21 wins, 0xbb
    # later write record wins    -> 21 wins, 0xbb
    b.add(lsn, 34, OP_PUT, k("tie_one"), b"\xaa"); lsn += 1
    b.add(lsn, 21, OP_PUT, k("tie_one"), b"\xbb"); lsn += 1
    b.add(lsn, 34, OP_COMMIT)
    b.add(lsn, 21, OP_COMMIT); lsn += 1

    # --- Group commit tie #2: the higher txid wrote SECOND.
    # correct (descending txid)  -> 60 wins, 0xdd
    # ascending txid             -> 55 wins, 0xcc
    # later write record wins    -> 60 wins, 0xdd
    # Together with tie #1 this separates all three readings.
    b.add(lsn, 55, OP_PUT, k("tie_two"), b"\xcc"); lsn += 1
    b.add(lsn, 60, OP_PUT, k("tie_two"), b"\xdd"); lsn += 1
    b.add(lsn, 55, OP_COMMIT)
    b.add(lsn, 60, OP_COMMIT); lsn += 1

    # --- Torn record that would otherwise win the key.
    b.add(lsn, 23, OP_PUT, k("torn_key"), b"\x10"); lsn += 1
    b.add(lsn, 23, OP_COMMIT); lsn += 1
    b.add(lsn, 25, OP_PUT, k("torn_key"), b"\x11", torn=True); lsn += 1
    b.add(lsn, 25, OP_COMMIT); lsn += 1

    # --- Torn COMMIT: the transaction is in-flight, so its writes vanish.
    b.add(lsn, 27, OP_PUT, k("torn_commit"), b"\x12"); lsn += 1
    b.add(lsn, 27, OP_COMMIT, torn=True); lsn += 1

    # --- Aborted transaction whose write would otherwise win.
    b.add(lsn, 29, OP_PUT, k("aborted"), b"\x20"); lsn += 1
    b.add(lsn, 29, OP_COMMIT); lsn += 1
    b.add(lsn, 31, OP_PUT, k("aborted"), b"\x21"); lsn += 1
    b.add(lsn, 31, OP_ABORT); lsn += 1

    # --- In-flight transaction: writes, never resolves.
    b.add(lsn, 33, OP_PUT, k("inflight"), b"\x22"); lsn += 1

    # --- DELETE wins over an earlier PUT: the key is absent, not empty.
    b.add(lsn, 35, OP_PUT, k("deleted"), b"\x30"); lsn += 1
    b.add(lsn, 35, OP_COMMIT); lsn += 1
    b.add(lsn, 37, OP_DELETE, k("deleted")); lsn += 1
    b.add(lsn, 37, OP_COMMIT); lsn += 1

    # --- PUT wins over an earlier DELETE: the key is present again.
    b.add(lsn, 39, OP_DELETE, k("resurrected")); lsn += 1
    b.add(lsn, 39, OP_COMMIT); lsn += 1
    b.add(lsn, 41, OP_PUT, k("resurrected"), b"\x31"); lsn += 1
    b.add(lsn, 41, OP_COMMIT); lsn += 1

    # --- Same transaction writes one key three times: the last one wins.
    b.add(lsn, 43, OP_PUT, k("rewritten"), b"\x40"); lsn += 1
    b.add(lsn, 43, OP_PUT, k("rewritten"), b"\x41"); lsn += 1
    b.add(lsn, 43, OP_PUT, k("rewritten"), b"\x42"); lsn += 1
    b.add(lsn, 43, OP_COMMIT); lsn += 1

    # --- Zero-length value: present, and serialises as "hex(key)=\n".
    b.add(lsn, 45, OP_PUT, k("empty_value"), b""); lsn += 1
    b.add(lsn, 45, OP_COMMIT); lsn += 1

    # --- Keys that stress byte ordering: a prefix sorts before its extension,
    # and 0x80+ bytes must compare unsigned.
    b.add(lsn, 47, OP_PUT, b"pre", b"\x50"); lsn += 1
    b.add(lsn, 47, OP_PUT, b"pre\x00", b"\x51"); lsn += 1
    b.add(lsn, 47, OP_PUT, b"pre\xff", b"\x52"); lsn += 1
    b.add(lsn, 47, OP_PUT, b"\xff\x01", b"\x53"); lsn += 1
    b.add(lsn, 47, OP_COMMIT); lsn += 1

    return lsn


def build_post_snapshot(b, lsn, snapshot_lsn):
    """Writes recorded before the snapshot whose COMMIT lands after it.

    A reader that compares each write record's own lsn against snapshot_lsn — the
    read-committed misreading — makes all of these visible.
    """
    assert lsn < snapshot_lsn, "pre-snapshot writes must precede the snapshot"
    b.add(lsn, 71, OP_PUT, k("late_commit_a"), b"\x60"); lsn += 1
    b.add(lsn, 73, OP_PUT, k("late_commit_b"), b"\x61"); lsn += 1
    b.add(lsn, 75, OP_PUT, k("deleted"), b"\x62"); lsn += 1

    lsn = snapshot_lsn + 1
    b.add(lsn, 71, OP_COMMIT); lsn += 1
    b.add(lsn, 73, OP_COMMIT); lsn += 1
    b.add(lsn, 75, OP_COMMIT); lsn += 1
    return lsn


def build_bulk(b, lsn, rng, txid, count):
    """Ordinary traffic, so the log is not a hand-checkable list of traps."""
    keys = [("bulk_%03d" % i).encode("ascii") for i in range(48)]
    open_txns = []
    parents = {}  # every record for a txid must carry the same parent

    for _ in range(count):
        roll = rng.random()

        if roll < 0.22 or not open_txns:
            parent = 0
            if open_txns and rng.random() < 0.25:
                parent = rng.choice(open_txns)
            parents[txid] = parent
            b.add(lsn, txid, OP_BEGIN, parent=parent)
            open_txns.append(txid)
            txid += 2
            lsn += 1
            continue

        active = rng.choice(open_txns)
        parent = parents[active]
        if roll < 0.70:
            key = rng.choice(keys)
            if rng.random() < 0.18:
                b.add(lsn, active, OP_DELETE, key, parent=parent)
            else:
                size = rng.randint(1, 6)
                value = bytes(rng.randrange(256) for _ in range(size))
                b.add(lsn, active, OP_PUT, key, value, parent=parent)
        elif roll < 0.92:
            b.add(lsn, active, OP_COMMIT, parent=parent)
            open_txns.remove(active)
        else:
            b.add(lsn, active, OP_ABORT, parent=parent)
            open_txns.remove(active)
        lsn += 1

    for active in list(open_txns):
        if rng.random() < 0.8:
            b.add(lsn, active, OP_COMMIT, parent=parents[active])
            lsn += 1
    return lsn, txid


def build_log(seed, bulk_count, snapshot_gap):
    rng = random.Random(seed)
    b = Builder()

    lsn = build_bulk(b, 1000, rng, 2000, bulk_count)[0]
    lsn = build_traps(b, lsn + 10)
    snapshot_lsn = lsn + snapshot_gap
    lsn = build_post_snapshot(b, lsn + 1, snapshot_lsn)
    build_bulk(b, lsn + 5, rng, 9000, bulk_count // 3)

    # Records must be non-decreasing in lsn and the parent of a txid must be
    # stable across its records; assert rather than trust the code above.
    seen_parent = {}
    previous = 0
    for rec_lsn, rec_txid, parent, _, _, _, _ in b.records:
        assert rec_lsn >= previous, "lsn went backwards at %d" % rec_lsn
        previous = rec_lsn
        if rec_txid in seen_parent:
            assert seen_parent[rec_txid] == parent, (
                "txid %d has inconsistent parents" % rec_txid)
        else:
            seen_parent[rec_txid] = parent

    return b.encode(snapshot_lsn)


def main():
    os.makedirs(HELD_OUT_DIR, exist_ok=True)

    with open(SHIPPED, "wb") as fh:
        fh.write(build_log(seed=20260818, bulk_count=520, snapshot_gap=40))

    for index in range(6):
        path = os.path.join(HELD_OUT_DIR, "held_%02d.bin" % (index + 1))
        with open(path, "wb") as fh:
            fh.write(build_log(seed=770 + index * 37,
                               bulk_count=300 + index * 45,
                               snapshot_gap=12 + index * 9))

    total = os.path.getsize(SHIPPED)
    print("shipped  %s  %d bytes" % (SHIPPED, total))
    for name in sorted(os.listdir(HELD_OUT_DIR)):
        path = os.path.join(HELD_OUT_DIR, name)
        total += os.path.getsize(path)
        print("held-out %s  %d bytes" % (path, os.path.getsize(path)))
    print("total %.1f KB" % (total / 1024.0))
    return 0


if __name__ == "__main__":
    sys.exit(main())
