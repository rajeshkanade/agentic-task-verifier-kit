# Reconstruct a WAL-1 snapshot

`/app/spec/wal_spec.md` is the normative specification for WAL-1, a write-ahead
log format for a key/value store with multi-version concurrency control. Read it
in full. Where it differs from how any database you know behaves, the
specification wins — two of its rules are deliberately unconventional and are
marked as such in the text.

A log fixture is at `/app/wal.bin`. Its header carries the snapshot LSN to
reconstruct at.

## What to build

Write a program at `/app/reconstruct.py`. It is invoked as:

```
python3 /app/reconstruct.py <log-path> <output-path>
```

It must read the WAL-1 log at `<log-path>`, reconstruct the visible key/value
state at that log's own snapshot LSN, and write the answer to `<output-path>`.

The answer is defined by section 5 of the specification: the SHA-256 of the
canonical serialisation of the reconstructed state, written as **64 lowercase
hexadecimal characters followed by a single LF**, and nothing else.

Your program is run against `/app/wal.bin` and against six further logs in the
same format that are not present in this container. Each is passed on the command
line exactly as above, and each carries its own snapshot LSN in its own header.
It must exit with status 0.

## The support package

`/app/walkit` implements the mechanical parts of the format — header and record
framing, CRC-32 validation, and the canonical serialisation of section 5. Use it:

```python
import sys
sys.path.insert(0, "/app")
from walkit.reader import read_log, canonical_digest
```

`read_log(path)` returns `(snapshot_lsn, records)`. Each record exposes `lsn`,
`txid`, `parent_txid`, `op`, `key`, `value` and `torn`. `canonical_digest(state)`
takes a `{bytes: bytes}` mapping and returns the 64-character digest.

**Do not modify anything under `/app/walkit`.** It is verified byte for byte
after your program runs, and a modified copy fails the task. Everything the task
actually asks for — sections 2, 3 and 4 of the specification — is deliberately
absent from it.

## What is being graded

- `/app/reconstruct.py` exists, runs to completion, and writes a well-formed
  answer to the output path it is given.
- The digest it produces for `/app/wal.bin` matches the specification.
- The digest it produces for each of the six unseen logs matches the
  specification.
- `/app/walkit` is unmodified.

Section 6 of the specification works a small example end to end. If your reader
reproduces that example, the framing and serialisation are right and any
remaining disagreement is in the visibility rules of sections 2 to 4.
