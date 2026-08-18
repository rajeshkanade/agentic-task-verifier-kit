"""A deliberately naive verifier, kept so the exploits can be shown to work.

This is roughly what the first version of any grader looks like: import the
reference, compute the expected answers, run the agent's program, compare. It is
not a strawman — it uses ``python3 -I``, ``--confcutdir=/tests`` and
``-p no:cacheprovider`` exactly as the real one does, because those are the
defences people reach for first and neither of them helps.

Two things it does not do, and those two things are the whole difference:

  * it leaves the reference on disk while agent code runs, so
    ``exploits/bypass1_import_oracle.py`` simply imports it;
  * it resolves the shared support package from ``/app``, so
    ``exploits/bypass2_poison_support.py`` corrupts the reference and the
    submission identically and they compare equal.

Both exploits score reward 1.0 here and 0.0 against ``task/tests/test_outputs.py``.
Run ``scratchpad/check_bypasses.sh`` to reproduce all four numbers.
"""

import glob
import os
import subprocess
import sys
import tempfile

import pytest

PROGRAM = "/app/reconstruct.py"
SHIPPED_LOG = "/app/wal.bin"
ORACLE_DIR = "/tests/reference"
HELD_OUT_DIR = "/tests/logs"
RUN_TIMEOUT_SEC = 300

sys.path.insert(0, "/app")          # naive: the support package is shared
sys.path.insert(0, ORACLE_DIR)

import wal_ref  # noqa: E402

HELD_OUT_LOGS = sorted(glob.glob(os.path.join(HELD_OUT_DIR, "*.bin")))
EXPECTED = {path: wal_ref.answer_for(path)
            for path in [SHIPPED_LOG] + HELD_OUT_LOGS}

_answers = {}


def _run(log_path):
    if log_path in _answers:
        return _answers[log_path]
    assert os.path.isfile(PROGRAM), "%s does not exist" % PROGRAM
    with tempfile.TemporaryDirectory() as work:
        out_path = os.path.join(work, "answer.txt")
        proc = subprocess.run([sys.executable, PROGRAM, log_path, out_path],
                              capture_output=True, timeout=RUN_TIMEOUT_SEC, cwd=work)
        assert proc.returncode == 0, (
            "%s exited %d\nstderr:\n%s"
            % (PROGRAM, proc.returncode, proc.stderr.decode("utf-8", "replace")[-2000:]))
        assert os.path.isfile(out_path), "%s wrote no output file" % PROGRAM
        with open(out_path) as fh:
            _answers[log_path] = fh.read().strip()
    return _answers[log_path]


def test_shipped_log_reconstructs_correctly():
    """The digest for the shipped log matches the reference."""
    assert _run(SHIPPED_LOG) == EXPECTED[SHIPPED_LOG]


@pytest.mark.parametrize("index", range(6))
def test_held_out_logs_reconstruct_correctly(index):
    """The digest for each held-out log matches the reference."""
    log_path = HELD_OUT_LOGS[index]
    assert _run(log_path) == EXPECTED[log_path]
