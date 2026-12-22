# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
import sys
from pathlib import Path

import pytest

HOST = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HOST))

from rigkit import config  # noqa: E402
from rigkit.library import Library  # noqa: E402

EXAMPLE = HOST / "laptop" / "configs" / "bench_example.json"


@pytest.fixture
def lib():
    return Library()


@pytest.fixture
def cfg():
    return config.load(EXAMPLE)
