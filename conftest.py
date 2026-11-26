# serve perché pytest mette la radice del progetto in sys.path
# (i test importano i package connectors/ e core/)
import sqlite3

import pytest

from core.db import SCHEMA_PATH


@pytest.fixture()
def con():
    """DB SQLite in memoria con lo schema del progetto."""
    c = sqlite3.connect(":memory:")
    c.executescript(SCHEMA_PATH.read_text())
    yield c
    c.close()
