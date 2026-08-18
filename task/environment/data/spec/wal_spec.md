# WAL-1 write-ahead log — normative specification

This document defines the WAL-1 log container and the rules for reconstructing the
visible key/value state at a snapshot. It is normative: where it differs from the
behaviour of any particular database engine, **this document wins**. Two rules
below are deliberately unconventional; they are marked and stated in full.

All integers are unsigned little-endian. All offsets are byte offsets.

## 1. Container

A WAL-1 file is a 24-byte header followed by `record_count` records, packed with
no padding or alignment between them.

### 1.1 Header

| Offset | Size | Field | Meaning |
|---|---|---|---|
| 0 | 4 | `magic` | ASCII `WAL1` |
| 4 | 2 | `version` | Always 1 |
| 6 | 2 | `flags` | Always 0 |
| 8 | 4 | `record_count` | Number of records that follow |
| 12 | 8 | `snapshot_lsn` | The snapshot to reconstruct at (§3) |
| 20 | 4 | `header_crc` | CRC-32 over bytes 0..19 inclusive |

A file whose `magic` is not `WAL1`, or whose `header_crc` does not match, is
malformed. The fixture shipped with this task is well-formed.

### 1.2 Record

| Offset | Size | Field |
|---|---|---|
| 0 | 8 | `lsn` |
| 8 | 4 | `txid` |
| 12 | 4 | `parent_txid` |
| 16 | 1 | `op` |
| 17 | 1 | `key_len` |
| 18 | 2 | `value_len` |
| 20 | `key_len` | `key` |
| 20 + `key_len` | `value_len` | `value` |
| 20 + `key_len` + `value_len` | 4 | `record_crc` |

Total record size is `24 + key_len + value_len`.

`op` values:

| Value | Op | `key_len` | `value_len` |
|---|---|---|---|
| 0 | `BEGIN` | 0 | 0 |
| 1 | `COMMIT` | 0 | 0 |
| 2 | `ABORT` | 0 | 0 |
| 3 | `PUT` | 1..255 | 0..65535 |
| 4 | `DELETE` | 1..255 | 0 |

`parent_txid` is 0 for a top-level transaction. A transaction never has itself as
parent, and parent chains never form a cycle.

`record_crc` is CRC-32 over the first `20 + key_len + value_len` bytes of the
record — that is, everything except the `record_crc` field itself.

`lsn` values are non-decreasing across the file, so file order is always `lsn`
order. Two or more records may share an `lsn` when they were flushed in the same
group commit. "Record order" below always means file order, which totally orders
every record including those sharing an `lsn`.

### 1.3 CRC-32

CRC-32/ISO-HDLC, as produced by `zlib.crc32` in the Python standard library:
polynomial `0x04C11DB7` reflected, initial value `0xFFFFFFFF`, final XOR
`0xFFFFFFFF`, reflected input and output.

### 1.4 Torn records

A record whose `record_crc` does not match its contents is **torn**. A torn
record is discarded: it contributes nothing to transaction outcome and nothing to
key state, exactly as if it had never been written.

Framing is still trusted. `key_len` and `value_len` of a torn record remain
correct, so parsing continues at the next record without resynchronisation, and a
torn record still counts toward `record_count`.

## 2. Transaction outcome

Consider only records that are not torn.

A transaction's **own outcome** is decided by the last `COMMIT` or `ABORT` record
carrying its `txid`, in record order:

- last such record is `COMMIT` → **committed**, with `commit_lsn` equal to that
  record's `lsn`;
- last such record is `ABORT` → **aborted**;
- no such record exists → **in-flight**.

`BEGIN` records carry no information used by this specification. They may be
absent for a transaction that has other records.

### 2.1 Effective outcome

A transaction is **retained** or **discarded** according to its own outcome and
that of its ancestors. Resolve as follows, starting from the transaction itself:

1. If its own outcome is `aborted` or `in-flight` → **discarded**.
2. If `parent_txid` is 0 → **retained**.
3. Otherwise let P be the transaction with `txid` equal to `parent_txid`:
   - P committed → resolve P by these same rules; the transaction is retained if
     and only if P is retained.
   - P in-flight → **discarded**.
   - **P aborted → retained if and only if this transaction's `commit_lsn` is
     strictly less than the `lsn` of the record that aborted P; otherwise
     discarded.**

> **Unconventional rule 1.** Step 3's abort case is inverted relative to
> PostgreSQL and most MVCC engines, where a subtransaction's commit is provisional
> and a parent abort discards it unconditionally. Under WAL-1, a subtransaction
> that committed *before* its parent aborted keeps its writes. A subtransaction
> whose commit record appears at or after the parent's abort record does not.
>
> When a subtransaction is retained under this rule, its ancestors' outcomes above
> the aborting parent are not consulted further; the resolution stops there.

### 2.2 Effective commit LSN

A retained transaction's **effective commit LSN** is its own `commit_lsn`. It is
never inherited from a parent, even when the parent committed later.

## 3. Visibility

A transaction is **visible** if it is retained and its effective commit LSN is
less than or equal to `snapshot_lsn` from the header.

Only the effective commit LSN is compared against `snapshot_lsn`. The `lsn` of an
individual `PUT` or `DELETE` record is never compared against `snapshot_lsn`; a
write made long before the snapshot is invisible if its transaction committed
after the snapshot.

## 4. Reconstructing state

Consider every non-torn `PUT` and `DELETE` record belonging to a visible
transaction. Group them by `key` (compared as raw bytes). Within each group,
select one winning record:

1. Highest effective commit LSN of the owning transaction.
2. **Tie → highest `txid`.**
3. Still tied → later in record order.

> **Unconventional rule 2.** Step 2 breaks ties by *descending* `txid`. The
> conventional choice is ascending `txid`, or ignoring `txid` entirely and taking
> whichever write record came later. Under WAL-1 the larger `txid` wins.
>
> Step 2 is reached whenever two transactions committed in the same group commit
> and both wrote the key, since §1.2 permits their `COMMIT` records to share an
> `lsn`. Step 3 is reached when one transaction wrote the same key more than once.

If the winning record is a `PUT`, the key is present with that record's `value`
(which may be zero bytes long). If the winning record is a `DELETE`, the key is
**absent** from the reconstructed state — it is not present with an empty value.

Keys with no visible write at all are absent.

## 5. Canonical form and the answer

Serialise the reconstructed state as follows.

1. Sort the present keys ascending by raw byte value. Shorter keys sort before
   longer keys that share their prefix, which is ordinary lexicographic ordering
   over byte strings.
2. For each key in that order emit one line: the key encoded as lowercase
   hexadecimal, then `=` (0x3D), then the value encoded as lowercase hexadecimal,
   then a single LF (0x0A). A zero-length value emits nothing between `=` and the
   LF.
3. Concatenate the lines. An empty state serialises to zero bytes.

The answer is the SHA-256 of that byte string, written as **64 lowercase
hexadecimal characters followed by a single LF**, and nothing else.

## 6. Worked micro-example

A log with `snapshot_lsn = 100` and these non-torn records:

```
lsn=10  txid=7  parent=0  BEGIN
lsn=11  txid=7  parent=0  PUT   key="a" value=0x01
lsn=12  txid=9  parent=7  PUT   key="a" value=0x02
lsn=13  txid=9  parent=7  COMMIT
lsn=14  txid=7  parent=0  ABORT
lsn=15  txid=4  parent=0  PUT   key="b" value=0x03
lsn=16  txid=4  parent=0  COMMIT
```

Transaction 7 aborted, so its own `PUT` at lsn 11 is discarded. Transaction 9
committed at lsn 13, and its parent 7 aborted at lsn 14; because 13 < 14, §2.1
retains transaction 9. Its effective commit LSN is 13, which is ≤ 100, so it is
visible and key `a` takes value `0x02`. Transaction 4 is visible and key `b`
takes value `0x03`.

Canonical form is `61=02\n62=03\n`, and the answer is the SHA-256 of those ten
bytes.
