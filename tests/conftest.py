"""Test isolation: never read or write a real install's save database or DDO client files."""

import os
import tempfile
from pathlib import Path

_TMP_DIR = Path(tempfile.mkdtemp(prefix="ddo_offline_tests_"))
os.environ.setdefault("DDO_OFFLINE_DB_PATH", str(_TMP_DIR / "ddo_offline_test.db"))
os.environ.setdefault("DDO_OFFLINE_NO_DAT_AUTOLOAD", "1")
