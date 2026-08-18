"""WAL-1 container reader and canonical serialiser.

Implements sections 1 and 5 of ``/app/spec/wal_spec.md``: header parsing, record
framing, CRC-32 validation, and the canonical hex serialisation the answer is
computed over. Section 2 (transaction outcome), section 3 (visibility) and
section 4 (state reconstruction) are the task and are not implemented here.
"""

import hashlib
import struct
import zlib

MAGIC = b"WAL1"
HEADER_SIZE = 24
RECORD_FIXED_SIZE = 20

OP_BEGIN = 0
OP_COMMIT = 1
OP_ABORT = 2
OP_PUT = 3
OP_DELETE = 4

OP_NAMES = {
    OP_BEGIN: "BEGIN",
    OP_COMMIT: "COMMIT",
    OP_ABORT: "ABORT",
    OP_PUT: "PUT",
    OP_DELETE: "DELETE",
}

_HEADER = struct.Struct("<4sHHIQI")
_RECORD_FIXED = struct.Struct("<QIIBBH")


class Record(object):
    """One WAL-1 record.

    ``torn`` is True when the stored CRC-32 does not match the record contents.
    Torn records are yielded rather than dropped so that a caller can count them;
    section 1.4 of the spec says what to do with them.
    """

    __slots__ = ("lsn", "txid", "parent_txid", "op", "key", "value", "torn")

    def __init__(self, lsn, txid, parent_txid, op, key, value, torn):
        self.lsn = lsn
        self.txid = txid
        self.parent_txid = parent_txid
        self.op = op
        self.key = key
        self.value = value
        self.torn = torn

    def __repr__(self):
        return "Record(lsn=%d, txid=%d, parent=%d, op=%s, key=%r, torn=%r)" % (
            self.lsn, self.txid, self.parent_txid,
            OP_NAMES.get(self.op, self.op), self.key, self.torn)


def read_log(path):
    """Parse a WAL-1 file. Returns ``(snapshot_lsn, [Record, ...])``.

    Raises ValueError if the header is malformed. Records are returned in file
    order, which the spec guarantees is also ascending ``lsn`` order.
    """
    with open(path, "rb") as fh:
        blob = fh.read()

    if len(blob) < HEADER_SIZE:
        raise ValueError("file is shorter than a WAL-1 header")

    magic, version, flags, count, snapshot_lsn, header_crc = _HEADER.unpack_from(blob, 0)
    if magic != MAGIC:
        raise ValueError("bad magic %r, expected %r" % (magic, MAGIC))
    if zlib.crc32(blob[:HEADER_SIZE - 4]) & 0xFFFFFFFF != header_crc:
        raise ValueError("header CRC mismatch")
    if version != 1:
        raise ValueError("unsupported version %d" % version)
    if flags != 0:
        raise ValueError("unsupported flags 0x%04x" % flags)

    records = []
    offset = HEADER_SIZE
    for index in range(count):
        if offset + RECORD_FIXED_SIZE > len(blob):
            raise ValueError("record %d starts past end of file" % index)
        lsn, txid, parent, op, key_len, value_len = _RECORD_FIXED.unpack_from(blob, offset)
        body_end = offset + RECORD_FIXED_SIZE + key_len + value_len
        if body_end + 4 > len(blob):
            raise ValueError("record %d runs past end of file" % index)

        key_at = offset + RECORD_FIXED_SIZE
        key = blob[key_at:key_at + key_len]
        value = blob[key_at + key_len:body_end]
        stored_crc = struct.unpack_from("<I", blob, body_end)[0]
        torn = (zlib.crc32(blob[offset:body_end]) & 0xFFFFFFFF) != stored_crc

        records.append(Record(lsn, txid, parent, op, key, value, torn))
        offset = body_end + 4

    return snapshot_lsn, records


def canonical_bytes(state):
    """Serialise ``{key: value}`` per section 5 of the spec.

    Keys sort ascending by raw bytes; each line is ``hex(key)=hex(value)`` with a
    trailing LF. An empty state serialises to ``b""``.
    """
    out = bytearray()
    for key in sorted(state):
        out += key.hex().encode("ascii")
        out += b"="
        out += state[key].hex().encode("ascii")
        out += b"\n"
    return bytes(out)


def canonical_digest(state):
    """SHA-256 of ``canonical_bytes(state)``, as 64 lowercase hex characters."""
    return hashlib.sha256(canonical_bytes(state)).hexdigest()
