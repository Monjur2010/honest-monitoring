# SPDX-License-Identifier: MIT
# Copyright (c) 2026 A M Monjur Hassan
import os
import time

import pytest


@pytest.fixture(autouse=True)
def fixed_zone():
    """Run every test in one zone so wall-clock arithmetic is the same on any machine."""
    old = os.environ.get("TZ")
    os.environ["TZ"] = "UTC"
    time.tzset()
    yield
    if old is None:
        os.environ.pop("TZ", None)
    else:
        os.environ["TZ"] = old
    time.tzset()
