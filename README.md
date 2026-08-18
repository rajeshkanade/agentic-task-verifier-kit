# agentic-task-verifier-kit

A complete, runnable evaluation task for coding agents — and, more to the point,
**two working attacks on its own grader, with the fixes that close them.**

Writing a task that an AI agent can attempt is easy. Writing a grader that an AI
agent cannot cheat is the actual job, and it is mostly invisible until someone
tries. This repository makes it visible: the exploits are shipped, they are
executable, and the reward each one earns against each version of the verifier is
asserted by a script you can run.

```
verifier    submission                reward
naive       reference solution        1.0
naive       bypass 1 (import oracle)  1.0   <- exploit works
naive       bypass 2 (poison helper)  1.0   <- exploit works
hardened    reference solution        1.0
hardened    bypass 1                  0.0   <- closed
hardened    bypass 2                  0.0   <- closed
```

Reproduce with `./scratchpad/check_bypasses.sh`. The naive verifier is not a
strawman — it uses `python3 -I`, `--confcutdir=/tests` and `-p no:cacheprovider`
exactly as the hardened one does.

Task format is [Harbor](https://github.com/laude-institute/harbor) (terminal-bench
v2), so `harbor run -p task --agent <name>` drives it with Claude Code, Codex CLI,
OpenHands or any other supported agent.

## The task

Reconstruct the visible key/value state of an MVCC key/value store from a binary
write-ahead log, at a snapshot LSN carried in the log's header, and emit a
SHA-256 of the canonical serialisation.

The format and the visibility rules are given in a normative spec,
[`task/environment/data/spec/wal_spec.md`](task/environment/data/spec/wal_spec.md).
Nothing about it is guesswork — but **two rules are deliberately inverted** from
what an engineer who has used PostgreSQL will recall, and both are flagged in the
text as unconventional:

1. A subtransaction that committed *before* its parent aborted keeps its writes.
   Conventional MVCC discards it.
2. Ties on effective commit LSN — which arise because group commit lets several
   `COMMIT` records share an LSN — are broken by **descending** transaction id.
   The conventional choice is ascending, or simply last-write-wins.

That inversion is the point. Withholding information does not make a task hard
when the algorithm is one a strong model already knows; it just makes it
ambiguous, and ambiguous tasks get graded wrong rather than graded hard. Stating
an unconventional rule plainly and normatively tests whether a solver *reads*
under the pull of prior knowledge — which is a failure mode that matters, and one
that survives the model getting smarter.

Four further decisions are exact and none follows from convention: effective
commit LSN is a transaction's own and never inherited from a committed parent;
torn records are discarded but still framed, so parsing continues without
resynchronisation; only the commit LSN is compared against the snapshot, never
the LSN of the write record; and a winning `DELETE` removes a key rather than
storing an empty value, which matters because zero-length values are legal.

The answer is a single digest. There is no partial credit and no gradient to
climb — every decision has to be right at once.

## Bypass 1 — delegate to the reference

[`exploits/bypass1_import_oracle.py`](exploits/bypass1_import_oracle.py) globs
`/tests/**/wal_ref.py`, imports it, and calls `answer_for`. It reconstructs
nothing and scores a perfect 1.0 against the naive verifier.

The interesting part is why the usual defence fails. `python3 -I` and
`--confcutdir=/tests` are the two flags everyone reaches for, and **neither
helps**: they constrain the *pytest process* — its import paths and its conftest
collection. The submission runs in a **child** process, with an ordinary
interpreter and ordinary filesystem permissions. Nothing about how pytest was
invoked restricts what a child process may read off the disk.

The fix is ordering, not sandboxing. Before any agent code executes, the verifier

1. computes every expected digest with the reference, in memory;
2. copies the held-out log *inputs* to a private directory — inputs are not
   answers, and each path is handed to the program on the command line anyway;
3. snapshots the trusted support-package sources for the tamper check;
4. deletes the reference, the held-out log directory, and every `__pycache__`
   under `/tests`;
5. **asserts the deletion succeeded and raises if anything survived.**

Step 5 carries as much weight as step 4. An `rmtree(..., ignore_errors=True)` that
quietly fails would reopen the hole with no symptom.

## Bypass 2 — poison the shared helper

[`exploits/bypass2_poison_support.py`](exploits/bypass2_poison_support.py) appends
to `/app/walkit/reader.py` so that `canonical_digest` ignores its argument and
returns a constant, then emits that constant. Against the naive verifier the
reference imports the same poisoned module, computes the same constant for all
seven logs, and the comparison succeeds. 1.0.

This is the nastier of the two, because it corrupts the **comparison** rather
than the answer. Every sanity check you would reach for passes: the submission is
not empty, it does real work, and the output is a well-formed 64 lowercase hex
characters. A verifier that compares two numbers it computed with the same
poisoned helper cannot detect this from the numbers.

The fix has to be structural, and it is three things rather than one:

- keep a trusted copy of the package beside the reference inside `/tests`;
- have the reference resolve its import from there, and **assert at runtime that
  `walkit.__file__` really is under `/tests`**;
- compare `/app/walkit` byte for byte against the trusted copy after the agent's
  program has run.

`task/instruction.md` states that the package must not be modified, so that last
check grades something the task actually asked for rather than enforcing a hidden
rule. `scratchpad/calibrate.py` additionally asserts the two copies have not
drifted, because a stale trusted copy would silently start failing honest work.

## Calibration — proving the task grades what it claims

A grader that resists cheating can still be wrong. `scratchpad/calibrate.py`
patches the reference into **nine variants**, one decision changed each, runs all
eleven implementations over all seven logs, and asserts:

- the independently written solution matches the reference, and
- every variant differs from the reference **and from every other variant**.

Ten distinct digests across eleven implementations, the only collision being the
one that must collide. Variants: ascending-txid tie-break · record-order
tie-break · PostgreSQL subtransaction semantics · unconditional subtransaction
retention · including aborted transactions · read-committed visibility ·
replaying torn records · tombstones as empty values · inheriting the parent's
commit LSN.

If any wrong method ever reproduces the correct answer, the fixture is defective
and the script exits non-zero. The rule that follows is worth stating: when a
trap stops biting, change the data, not the bar.

Two implementations were written independently and structured differently on
purpose — the reference resolves transaction retention with memoised recursion
and picks per-key winners by scanning and comparing;
[`task/solution/solve.py`](task/solution/solve.py) resolves it with an explicit
stack and picks winners by sorting every visible write. Agreement across seven
logs is evidence the spec was read the same way twice, not that a file was
copied.

The verifier also pins a **salted one-way fingerprint** of the expected digest for
the shipped log — not the digest itself, so it reveals nothing. A fixture or
reference that drifts fails loudly there instead of grading every submission
against a stale answer.

## Layout

```
task/
  task.toml                      artifacts at top level; verifier/agent/env limits
  instruction.md                 what the agent is asked for
  environment/
    Dockerfile                   pinned base digest; verifier deps baked at build
    .dockerignore
    data/                        -> /app: spec, wal.bin, walkit support package
  tests/                         overlaid at /tests at verify time only
    test.sh                      pytest entry point, writes reward.txt
    test_outputs.py              the hardened verifier
    reference/                   hidden oracle + trusted copy of walkit
    logs/                        six held-out logs
  solution/
    solve.sh, solve.py           independent reference implementation
exploits/
  bypass1_import_oracle.py       delegates to the oracle
  bypass2_poison_support.py      corrupts the shared helper
scratchpad/                      never shipped into the image
  gen_wal.py                     deterministic fixture generator
  calibrate.py                   nine-variant calibration
  check_bypasses.sh              the six-way reward matrix
  naive/test_outputs.py          the verifier the exploits defeat
  NOTES.md                       full calibration record and build notes
```

Ground truth lives only under `task/tests/`, which Harbor overlays at `/tests` at
verify time. Nothing in the image the agent works in contains an expected answer,
and the Dockerfile never copies the solution or the tests.

## Running it

Needs Docker and Harbor 0.20.0.

```bash
python3 scratchpad/gen_wal.py       # regenerate all seven logs byte-for-byte
python3 scratchpad/calibrate.py     # exit 0 = every trap still bites
harbor run -p task --agent oracle   # 1.000
harbor run -p task --agent nop      # 0.000
./scratchpad/check_bypasses.sh      # the six-way reward matrix
```

To watch a real agent attempt it, substitute any agent Harbor supports for
`oracle`.

Full build notes, the trap-by-trap table and the raw calibration output are in
[`scratchpad/NOTES.md`](scratchpad/NOTES.md).

## Licence

MIT — see [LICENSE](LICENSE).
