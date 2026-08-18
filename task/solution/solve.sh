#!/bin/bash
# Reference solution: install the conformant WAL-1 reader at /app/reconstruct.py
# and smoke-run it on the shipped log, so a broken install fails here rather than
# during grading. Every digest is produced by real computation in that program —
# nothing about the expected answer is precomputed or stored.
set -euo pipefail

cp /solution/solve.py /app/reconstruct.py
chmod +x /app/reconstruct.py

python3 /app/reconstruct.py /app/wal.bin /tmp/wal_smoke.txt
cat /tmp/wal_smoke.txt
rm -f /tmp/wal_smoke.txt
