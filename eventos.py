"""
Live events from the translator scripts to the web panel.

With --eventos a script also writes one line per event to its output: PREFIX + JSON.
Everything else it prints stays as it was, so the console windows look the same.
"""

import json
import sys

PREFIX = "@EVT "
enabled = False


def emit(kind, **data):
    if enabled:
        # Own line in a single write, so text printed by another thread cannot split it.
        sys.stdout.write("\n" + PREFIX + json.dumps({"kind": kind, **data}) + "\n")
        sys.stdout.flush()


def parse(line):
    """The event in a line of output, or None if it is ordinary text."""
    if not line.startswith(PREFIX):
        return None
    try:
        return json.loads(line[len(PREFIX):])
    except ValueError:
        return None
