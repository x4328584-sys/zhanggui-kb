#!/bin/sh
set -eu
if [ -x .venv/Scripts/python.exe ]; then
    py=.venv/Scripts/python.exe
elif [ -x .venv/bin/python ]; then
    py=.venv/bin/python
else
    py=python
fi
"$py" -B -X utf8 tests/ci_checks.py secrets --staged
if [ "$py" = ".venv/Scripts/python.exe" ]; then
    "$py" -B -X utf8 tests/ci_checks.py deps --profile cuda
fi
