"""One flat JSON object per line on stdout (the consumer is an agent/CI, not a human).

Deliberately stdlib-only and ANSI-free: a Rich table would pollute the file the
caller parses. Mirrors meeting-asr's ``evals/_log.py`` intent without the
structlog dependency.
"""

from __future__ import annotations

import json
import sys


def log(event: str, **fields: object) -> None:
    record = {"event": event, **fields}
    sys.stdout.write(json.dumps(record, ensure_ascii=False) + "\n")
    sys.stdout.flush()
