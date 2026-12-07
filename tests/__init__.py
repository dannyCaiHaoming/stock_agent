"""Deterministic verification for Portfolio Council.

Importing this package (every `unittest discover -s tests -t .` run does) points the data, cache and
history roots at a fresh temporary directory unless the caller already set them, so no test can write to
`.local/data`, `.local/cache` or read the real public-history archive by accident.
"""

import os as _os
import tempfile as _tempfile

_SCRATCH = _tempfile.mkdtemp(prefix="stock-agent-tests-")
for _name, _sub in (("STOCK_AGENT_DATA_DIR", "data"), ("STOCK_AGENT_CACHE_DIR", "cache"),
                    ("STOCK_AGENT_HISTORY_DIR", "history")):
    _os.environ.setdefault(_name, _os.path.join(_SCRATCH, _sub))
