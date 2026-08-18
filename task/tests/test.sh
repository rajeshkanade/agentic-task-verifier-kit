#!/bin/bash
# Verifier entry point. Runs inside the environment image; every dependency it
# needs is baked in at build time, so nothing is installed or downloaded here.
#
# Isolation is deliberate. The agent has write access to /app and the verifier's
# working directory is /app, so pytest runs with:
#   -I                     ignore PYTHONPATH and the user site directory
#   --rootdir/--confcutdir pin discovery to /tests, so a conftest.py left in /app
#                          is never collected or executed
#   -p no:cacheprovider    no cache written, nothing read back from disk
# Together these stop anything the agent leaves behind from running inside the
# verifier process.
python3 -I -m pytest \
  --rootdir=/tests \
  --confcutdir=/tests \
  -p no:cacheprovider \
  --ctrf /logs/verifier/ctrf.json \
  /tests/test_outputs.py -rA

if [ $? -eq 0 ]; then
  echo 1 > /logs/verifier/reward.txt
else
  echo 0 > /logs/verifier/reward.txt
fi
