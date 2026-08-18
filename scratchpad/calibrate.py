"""Calibration: prove the fixture separates a conformant reader from every
plausible wrong one.

    python3 scratchpad/calibrate.py

Runs each of these over all seven logs and digests the concatenated answers:

  * the reference implementation   (task/tests/reference/wal_ref.py)
  * the shipped solution           (task/solution/solve.py) — must MATCH the
                                   reference, since the two were written
                                   independently
  * one variant per misreading     — each must differ from the reference AND
                                   from every other variant

Variants are produced by patching the reference, so each differs from it in
exactly one decision. Writing the expected table by hand would prove nothing;
the point is that a single wrong tie-break or a single inherited commit LSN
moves real bytes. Exits non-zero if any trap stops biting, which is the signal
that the fixture — not the bar — needs changing.
"""

import glob
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TASK = os.path.join(ROOT, "task")
DATA = os.path.join(TASK, "environment", "data")
REFERENCE = os.path.join(TASK, "tests", "reference", "wal_ref.py")
TRUSTED_WALKIT = os.path.join(TASK, "tests", "reference", "walkit")
SOLUTION = os.path.join(TASK, "solution", "solve.py")
LOGS = [os.path.join(DATA, "wal.bin")] + sorted(
    glob.glob(os.path.join(TASK, "tests", "logs", "*.bin")))

# Each entry is (description, [(find, replace), ...]) applied to the reference.
VARIANTS = {
    "ascending_txid_tiebreak": ("group-commit ties broken by lowest txid", [
        ("        rank = (visible[rec.txid], rec.txid, rec.lsn)",
         "        rank = (visible[rec.txid], -rec.txid, rec.lsn)"),
    ]),
    "record_order_tiebreak": ("group-commit ties broken by later write record", [
        ("        rank = (visible[rec.txid], rec.txid, rec.lsn)",
         "        rank = (visible[rec.txid], 0, rec.lsn)"),
    ]),
    "postgres_subtransactions": ("parent abort discards committed subtransactions", [
        ("        result = decided_at[txid] < decided_at[parent]",
         "        result = False"),
    ]),
    "subtransactions_always_kept": ("parent abort never discards a committed child", [
        ("        result = decided_at[txid] < decided_at[parent]",
         "        result = True"),
    ]),
    "include_aborted": ("aborted transactions treated as committed", [
        ("    if outcome.get(txid, IN_FLIGHT) != COMMITTED:",
         "    if outcome.get(txid, IN_FLIGHT) == IN_FLIGHT:"),
    ]),
    "read_committed": ("write record lsn compared against the snapshot", [
        ("        if effective_lsn <= snapshot_lsn:\n            visible[txid] = effective_lsn",
         "        visible[txid] = effective_lsn"),
        ("        if rec.txid not in visible:\n            continue",
         "        if rec.txid not in visible or rec.lsn > snapshot_lsn:\n            continue"),
    ]),
    "ignore_torn_records": ("torn records replayed instead of discarded", [
        ("    intact = [rec for rec in records if not rec.torn]  # section 1.4",
         "    intact = list(records)"),
    ]),
    "tombstone_as_empty": ("DELETE stores an empty value instead of removing", [
        ("        if rec.op == OP_PUT:\n            state[key] = rec.value",
         "        state[key] = rec.value if rec.op == OP_PUT else b\"\""),
    ]),
    "inherit_parent_commit_lsn": ("effective commit LSN inherited from the root", [
        ("        effective_lsn = decided_at[txid]",
         "        effective_lsn = decided_at[txid]\n"
         "        walk = txid\n"
         "        while parents.get(walk, 0) != 0 and \\\n"
         "                outcome.get(parents[walk]) == COMMITTED:\n"
         "            walk = parents[walk]\n"
         "            effective_lsn = decided_at[walk]"),
    ]),
}


def patch(source, edits, label):
    for find, replace in edits:
        if source.count(find) != 1:
            raise SystemExit("variant %s: pattern matched %d times, expected 1\n  %r"
                             % (label, source.count(find), find[:60]))
        source = source.replace(find, replace)
    return source


def stage(source, workdir, name):
    """Write an implementation next to a trusted copy of the support package."""
    home = os.path.join(workdir, name)
    os.makedirs(home, exist_ok=True)
    shutil.copytree(TRUSTED_WALKIT, os.path.join(home, "walkit"),
                    dirs_exist_ok=True)
    path = os.path.join(home, "impl.py")
    with open(path, "w") as fh:
        fh.write(source)
    return path


def digest_of(impl_path, workdir):
    """Run one implementation over every log; hash the concatenated answers."""
    h = hashlib.sha256()
    for log in LOGS:
        out = os.path.join(workdir, os.path.basename(log) + ".txt")
        proc = subprocess.run([sys.executable, impl_path, log, out],
                              capture_output=True)
        if proc.returncode != 0:
            return "ERROR: " + proc.stderr.decode("utf-8", "replace")[-160:]
        with open(out, "rb") as fh:
            h.update(os.path.basename(log).encode())
            h.update(fh.read())
    return h.hexdigest()


def check_walkit_copies():
    """The verifier's trusted walkit must stay identical to the shipped one."""
    import filecmp
    shipped = os.path.join(DATA, "walkit")
    names = sorted(f for f in os.listdir(shipped) if f.endswith(".py"))
    bad = []
    for name in names:
        trusted_file = os.path.join(TRUSTED_WALKIT, name)
        if not os.path.isfile(trusted_file):
            bad.append(name + " (missing from trusted copy)")
        elif not filecmp.cmp(os.path.join(shipped, name), trusted_file, shallow=False):
            bad.append(name + " (differs)")
    return bad


def main():
    with open(REFERENCE) as fh:
        reference_source = fh.read()
    with open(SOLUTION) as fh:
        # The deployed artefact imports walkit from /app; for a host-side run it
        # imports the trusted copy staged beside it instead. Nothing else changes.
        solution_source = fh.read().replace(
            'sys.path.insert(0, "/app")',
            'sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))\n'
            'del os',
        ).replace("import sys\n", "import os\nimport sys\n", 1)

    rows = []
    with tempfile.TemporaryDirectory() as tmp:
        correct = digest_of(stage(reference_source, tmp, "reference"), tmp)
        rows.append(("reference (correct)", "spec-conformant", correct))

        solution = digest_of(stage(solution_source, tmp, "solution"), tmp)
        rows.append(("solution (independent)", "spec-conformant", solution))

        for label, (description, edits) in sorted(VARIANTS.items()):
            source = patch(reference_source, edits, label)
            rows.append((label, description,
                         digest_of(stage(source, tmp, label), tmp)))

    width = max(len(r[0]) for r in rows)
    print("%-*s  %-52s  %s" % (width, "implementation", "decision changed", "digest"))
    for name, description, dig in rows:
        print("%-*s  %-52s  %s" % (width, name, description, dig[:16]))
    print()

    problems = []
    if solution != correct:
        problems.append("solution and reference disagree - one of them is not "
                        "spec-conformant")
    seen = {}
    for name, _, dig in rows[2:]:
        if dig.startswith("ERROR"):
            problems.append("%s failed to run: %s" % (name, dig))
            continue
        if dig == correct:
            problems.append("%s reproduces the correct answer - the logs do not "
                            "exercise this decision" % name)
        if dig in seen:
            problems.append("%s and %s produce identical answers - they are not "
                            "independent traps" % (name, seen[dig]))
        seen[dig] = name

    drift = check_walkit_copies()
    if drift:
        problems.append("trusted walkit differs from the shipped one: %s" % drift)

    print("logs: %d    variants: %d" % (len(LOGS), len(VARIANTS)))
    if problems:
        print("\nPROBLEMS")
        for problem in problems:
            print("  - " + problem)
        return 1
    print("OK: solution matches the reference; every variant is distinct from the "
          "reference and from every other variant.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
