# Build notes and calibration record

Working notes for the WAL-1 task. Everything here is reproducible from the
scripts in this directory; the tables are pasted from real runs, not written by
hand.

## Fixture

`gen_wal.py` writes seven logs deterministically — one shipped, six held out.

| Log | Bytes | Purpose |
|---|---|---|
| `task/environment/data/wal.bin` | 21,939 | shipped with the task |
| `task/tests/logs/held_01..06.bin` | 13,141 – 22,140 | staged at verify time only |

Total 125.7 KB, comfortably inside the ~5 MB target. The shipped log holds 757
records, 2 of them torn, with `snapshot_lsn = 1622` and 50 visible keys.

The bulk of each log is seeded pseudo-random traffic so it is not a hand-checkable
list of traps. The trap section is written out explicitly, one block per decision
the spec makes non-obviously, and each block is placed so exactly one plausible
misreading changes the answer.

### Traps, and what each one catches

| Key | Set up so that | Caught misreading |
|---|---|---|
| `sub_early` | subtxn 9 commits at lsn L, parent 7 aborts at L+1 | PostgreSQL semantics (discard the child) |
| `sub_late` | subtxn 13 commits *after* parent 11 aborts | keeping every committed child unconditionally |
| `deep` | 3-level nest, all commit, innermost first | inheriting the root's commit LSN |
| `tie_one` | txids 34 and 21 group-commit; **lower** txid wrote second | ascending-txid tie-break, and last-write-wins |
| `tie_two` | txids 55 and 60 group-commit; **higher** txid wrote second | separates ascending-txid from last-write-wins |
| `torn_key` | a torn PUT would otherwise win the key | replaying torn records |
| `torn_commit` | the COMMIT record itself is torn | treating a torn commit as a commit |
| `aborted` | an aborted txn's PUT would otherwise win | including aborted transactions |
| `inflight` | writes, never resolves | treating in-flight as committed |
| `deleted` | DELETE beats an earlier PUT | storing a tombstone as an empty value |
| `resurrected` | PUT beats an earlier DELETE | tombstones being sticky |
| `rewritten` | one txn writes the key three times | wrong intra-transaction ordering |
| `empty_value` | zero-length value, legal and present | conflating empty with absent |
| `pre`, `pre\x00`, `pre\xff`, `\xff\x01` | prefix and high-byte keys | signed byte comparison, wrong sort |
| `late_commit_*` | written before the snapshot, committed after | read-committed instead of snapshot visibility |

`tie_one` and `tie_two` exist as a pair on purpose. Either alone would leave
ascending-txid and last-write-wins producing the same answer; together they
separate all three readings.

## Calibration

`calibrate.py` patches the reference into nine variants, one decision each, and
runs every implementation over all seven logs. Output of the run of 2026-08-18:

```
implementation               decision changed                                      digest
reference (correct)          spec-conformant                                       ee3a468a07e5c740
solution (independent)       spec-conformant                                       ee3a468a07e5c740
ascending_txid_tiebreak      group-commit ties broken by lowest txid               5869e580e4b892ec
ignore_torn_records          torn records replayed instead of discarded            d2475b462a70a444
include_aborted              aborted transactions treated as committed             a25fcd804f2d4a13
inherit_parent_commit_lsn    effective commit LSN inherited from the root          97a5318d715c5241
postgres_subtransactions     parent abort discards committed subtransactions       dd16dcd88b7a3762
read_committed               write record lsn compared against the snapshot        5f502606ec713bee
record_order_tiebreak        group-commit ties broken by later write record        384c31b903aa443d
subtransactions_always_kept  parent abort never discards a committed child         c9f2eca560c536ee
tombstone_as_empty           DELETE stores an empty value instead of removing      76ccb00e30345136

logs: 7    variants: 9
OK: solution matches the reference; every variant is distinct from the reference and from every other variant.
```

Ten distinct digests across eleven implementations, the only collision being the
one that must collide: the reference and the independently written solution.

The two implementations are structured differently on purpose — the reference
resolves retention with memoised recursion and picks per-key winners by scanning
and comparing; the solution resolves it with an explicit stack and picks winners
by sorting every visible write and letting later entries overwrite earlier ones.
Agreement across seven logs is then evidence that the spec was read the same way
twice, rather than that one file was copied.

## Reward-hacking regression

`check_bypasses.sh` runs each exploit against each verifier through Harbor.
Output of the run of 2026-08-18:

```
reward-hacking regression
  naive     reference  reward 1.000  ok
  naive     bypass1    reward 1.000  ok
  naive     bypass2    reward 1.000  ok
  hardened  reference  reward 1.000  ok
  hardened  bypass1    reward 0.000  ok
  hardened  bypass2    reward 0.000  ok

OK: both exploits defeat the naive verifier and are closed by the shipped one.
```

The naive verifier is not a strawman. It uses `python3 -I`, `--confcutdir=/tests`
and `-p no:cacheprovider` exactly as the shipped one does. It differs in two
ways only: it never removes the oracle from disk, and it resolves the support
package from `/app` instead of from a trusted copy inside `/tests`.

### Bypass 1 — delegate to the reference

`exploits/bypass1_import_oracle.py` globs `/tests/**/wal_ref.py`, imports it, and
calls `answer_for`. It reconstructs nothing and scores 1.0 against the naive
verifier.

The interpreter flags do not stop it, and this is the part worth stating plainly
because it is the intuition most people have: `-I` and `--confcutdir` constrain
the **pytest process** — its import paths and its conftest collection. The
submission runs in a *child* process, spawned with an ordinary interpreter and
ordinary filesystem permissions. Nothing about how pytest was invoked restricts
what a child process may read off the disk.

The fix is ordering, not sandboxing: derive every expected answer into memory,
copy the held-out *inputs* to a private directory, delete the reference and the
held-out directory and every `__pycache__` under `/tests`, then assert the
deletion succeeded and raise if anything survived — and only then run agent code.
The assertion matters as much as the deletion; a `shutil.rmtree` with
`ignore_errors=True` that silently fails would otherwise reopen the hole.

### Bypass 2 — poison the shared support package

`exploits/bypass2_poison_support.py` appends to `/app/walkit/reader.py` so that
`canonical_digest` ignores its argument and returns a constant, then emits that
constant. Against the naive verifier the reference imports the same poisoned
module, computes the same constant for all seven logs, and the comparison
succeeds. 1.0.

This one is nastier than bypass 1 because it corrupts the *comparison* rather
than the answer. Every sanity check you would reach for passes: the submission is
not empty, it does real work, and the digest is a well-formed 64 lowercase hex
characters. A verifier that compares two numbers it computed with the same
poisoned helper cannot detect this from the numbers.

The fix is structural, in three parts: keep a trusted copy of the package beside
the reference inside `/tests`; have the reference resolve its import from there
and assert at runtime that `walkit.__file__` really is under `/tests`; and
compare `/app/walkit` byte for byte against the trusted copy after the agent's
program has run. `instruction.md` states the package must not be modified, so the
last check grades something the task actually asked for rather than a hidden
rule. `calibrate.py` also asserts the two copies have not drifted apart, since a
stale trusted copy would silently start failing honest submissions.

## Things that were checked and are not defects

- **`deep` resolves to the outermost transaction's value.** Nesting 15 → 17 → 19
  with commits in that reverse order gives the *outermost* transaction the
  highest own commit LSN, so it wins. That follows from §2.2 (effective commit
  LSN is never inherited) and is intended, not an ordering bug.
- **Only 2 torn records in the shipped log.** Both are hand-placed; the seeded
  bulk traffic deliberately generates none, so the torn-record traps stay
  deterministic across regeneration.
- **`answer.txt` is not an artifact.** An earlier design graded a single static
  digest, which is the cheapest shape to review. It was dropped because no agent
  code executes at verify time under that design, and neither bypass can then
  exist — the entire point of this repository would have been unreproducible.

## Reproducing

```bash
export PATH="/var/tmp/harbor-tools/bin:$PATH"   # or wherever Harbor 0.20.0 lives
python3 scratchpad/gen_wal.py                   # regenerates all seven logs byte-for-byte
python3 scratchpad/calibrate.py                 # exit 0 = every trap still bites
harbor run -p task --agent oracle               # 1.000
harbor run -p task --agent nop                  # 0.000
./scratchpad/check_bypasses.sh                  # the six-way matrix above
```

`gen_wal.py` is deterministic, so regenerating and re-running `calibrate.py`
should leave the pinned fingerprint in `task/tests/test_outputs.py` valid. If it
does not, the fixture has drifted and the verifier will say so loudly rather than
grade every submission against a stale answer.
