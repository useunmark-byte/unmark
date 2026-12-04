import os
import tempfile

# Must be set before app modules are imported so tests never touch the real database.
os.environ["UNMARK_DB"] = os.path.join(tempfile.mkdtemp(prefix="unmark-test-"), "test.db")

import pytest


@pytest.fixture(autouse=True)
def _reset_rate_limits():
    from app import ratelimit
    ratelimit.reset()
    yield
