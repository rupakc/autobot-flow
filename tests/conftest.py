"""Root conftest: load the shared isolation before any test module is imported."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import isolation

isolation.isolate()
