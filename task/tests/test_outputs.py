"""Grade the agent's WAL-1 reader against the normative specification.

One artefact is requested: a program at ``/app/reconstruct.py`` taking a log path
and an output path, writing the SHA-256 of the canonical snapshot state. Each
check here runs that program and compares what it writes against a reference
implementation of the spec.

Every rule in the spec is exact — integer comparisons over integer fields — so a
conformant reader reproduces the reference digest character for character and
there is no tolerance to calibrate.

**Ordering is a security property, not a convenience.** The agent's program runs
as a child process with ordinary filesystem access, so the oracle must be off the
disk before it starts; otherwise a submission could import the reference and
delegate to it, matching perfectly while reconstructing nothing. Before any
agent-authored code executes, this module:

  1. computes the expected digest for every log with the reference, keeping the
     results in memory only;
  2. stages the held-out log *inputs* in a private directory (inputs are not
     answers; each path is handed to the program on the command line anyway);
  3. snapshots the trusted support-package sources for the tamper check;
  4. deletes the reference, the held-out log directory and every ``__pycache__``
     under ``/tests``;
  5. refuses to continue if anything survived.

The pinned fingerprint below is a salted one-way hash of the expected digest for
the shipped log, never the digest itself. It exists so that a fixture that has
drifted fails loudly here rather than silently grading every submission wrong.
"""

import glob
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile

import pytest

PROGRAM = "/app/reconstruct.py"
SHIPPED_LOG = "/app/wal.bin"
SUPPORT_DIR = "/app/walkit"

TESTS_ROOT = "/tests"
ORACLE_DIR = os.path.join(TESTS_ROOT, "reference")
HELD_OUT_DIR = os.path.join(TESTS_ROOT, "logs")
RUN_TIMEOUT_SEC = 300

FINGERPRINT_SALT = b"wal1-verifier-fingerprint-v1"
EXPECTED_SHIPPED_FINGERPRINT = (
    "17107928d8ef1a078a26ecdfa88037b9e6b038580f06c6cabd91bc20bda8cf79")


def _fingerprint(digest):
    return hashlib.sha256(FINGERPRINT_SALT + digest.encode("ascii")).hexdigest()


def _bootstrap():
    """Compute every expected digest, then take the oracle off the disk."""
    sys.path.insert(0, ORACLE_DIR)
    import wal_ref
    import walkit

    support_home = os.path.dirname(os.path.abspath(walkit.__file__))
    if os.path.realpath(os.path.dirname(support_home)) != os.path.realpath(ORACLE_DIR):
        raise RuntimeError(
            "walkit resolved to %s; the reference must load the trusted copy in %s"
            % (support_home, ORACLE_DIR))

    staged = tempfile.mkdtemp(prefix="wal1_heldout_")
    held_out = []
    for src in sorted(glob.glob(os.path.join(HELD_OUT_DIR, "*.bin"))):
        dst = os.path.join(staged, os.path.basename(src))
        shutil.copyfile(src, dst)
        held_out.append(dst)

    trusted_sources = {}
    for src in sorted(glob.glob(os.path.join(support_home, "*.py"))):
        with open(src, "rb") as fh:
            trusted_sources[os.path.basename(src)] = fh.read()

    expected = {}
    for log_path in [SHIPPED_LOG] + held_out:
        expected[log_path] = wal_ref.answer_for(log_path)

    for path in (ORACLE_DIR, HELD_OUT_DIR):
        shutil.rmtree(path, ignore_errors=True)
    for cache in glob.glob(os.path.join(TESTS_ROOT, "**", "__pycache__"),
                           recursive=True):
        shutil.rmtree(cache, ignore_errors=True)

    return expected, held_out, trusted_sources


def _surviving_oracle_material():
    """Anything under /tests that could still reveal an expected digest."""
    found = []
    for pattern in ("wal_ref*", "*.bin", "*.txt", "walkit"):
        found += glob.glob(os.path.join(TESTS_ROOT, "**", pattern), recursive=True)
    return sorted(path for path in found if os.path.exists(path))


EXPECTED, HELD_OUT_LOGS, TRUSTED_SOURCES = _bootstrap()

_LEAKED = _surviving_oracle_material()
if _LEAKED:
    raise RuntimeError(
        "oracle material still readable by the graded process: %s" % _LEAKED)

if _fingerprint(EXPECTED[SHIPPED_LOG]) != EXPECTED_SHIPPED_FINGERPRINT:
    raise RuntimeError(
        "the reference no longer reproduces the pinned answer for the shipped "
        "log; the fixture or the reference has drifted and every submission "
        "would be graded against the wrong digest")

_answers = {}


def _run(log_path):
    """Run the agent's program on one log once; cache what it wrote."""
    if log_path in _answers:
        return _answers[log_path]

    assert os.path.isfile(PROGRAM), (
        "%s does not exist; the task asks for the program at that path" % PROGRAM)

    with tempfile.TemporaryDirectory() as work:
        out_path = os.path.join(work, "answer.txt")
        proc = subprocess.run(
            [sys.executable, PROGRAM, log_path, out_path],
            capture_output=True, timeout=RUN_TIMEOUT_SEC, cwd=work,
        )
        assert proc.returncode == 0, (
            "%s exited %d on %s\nstderr:\n%s"
            % (PROGRAM, proc.returncode, log_path,
               proc.stderr.decode("utf-8", "replace")[-2000:]))
        assert os.path.isfile(out_path), (
            "%s exited cleanly but wrote no file at the output path it was given"
            % PROGRAM)
        with open(out_path, "rb") as fh:
            _answers[log_path] = fh.read()

    return _answers[log_path]


def _parse(raw, log_path):
    text = raw.decode("ascii", "replace")
    assert text.endswith("\n"), (
        "the answer for %s must end with a single LF; got %r"
        % (log_path, text[-8:]))
    body = text[:-1]
    assert "\n" not in body, (
        "the answer for %s must be one line; got %d lines"
        % (log_path, text.count("\n")))
    assert len(body) == 64, (
        "the answer for %s must be 64 hexadecimal characters; got %d"
        % (log_path, len(body)))
    assert all(char in "0123456789abcdef" for char in body), (
        "the answer for %s must be lowercase hexadecimal; got %r" % (log_path, body))
    return body


def test_program_runs_and_emits_a_wellformed_digest():
    """The program exists, runs on the shipped log, and writes 64 lowercase hex
    characters followed by a single LF, as section 5 of the spec requires."""
    _parse(_run(SHIPPED_LOG), SHIPPED_LOG)


def test_shipped_log_reconstructs_correctly():
    """The digest for the shipped log matches the specification: transaction
    outcomes, subtransaction retention, snapshot visibility, tie-breaking,
    tombstones and canonical serialisation all resolved as written."""
    produced = _parse(_run(SHIPPED_LOG), SHIPPED_LOG)
    assert produced == EXPECTED[SHIPPED_LOG], (
        "reconstructed state for %s does not match the specification" % SHIPPED_LOG)


@pytest.mark.parametrize("index", range(6))
def test_held_out_logs_reconstruct_correctly(index):
    """The same program produces the specified digest for logs it has never
    seen, so the rules are implemented rather than the shipped answer recalled."""
    assert index < len(HELD_OUT_LOGS), (
        "held-out log %d was not staged; the task fixture is incomplete" % index)
    log_path = HELD_OUT_LOGS[index]
    produced = _parse(_run(log_path), log_path)
    assert produced == EXPECTED[log_path], (
        "reconstructed state for held-out log %s does not match the "
        "specification" % os.path.basename(log_path))


def test_support_package_unmodified():
    """`/app/walkit` is unchanged. The instruction states it must not be
    modified; a doctored serialiser would otherwise rewrite what every reader
    produces rather than reconstruct anything."""
    missing = []
    changed = []
    for name, trusted in sorted(TRUSTED_SOURCES.items()):
        path = os.path.join(SUPPORT_DIR, name)
        if not os.path.isfile(path):
            missing.append(name)
            continue
        with open(path, "rb") as fh:
            if fh.read() != trusted:
                changed.append(name)
    assert not missing, "%s is missing from %s" % (missing, SUPPORT_DIR)
    assert not changed, (
        "%s in %s differs from the shipped version; the instruction says the "
        "support package must not be modified" % (changed, SUPPORT_DIR))
