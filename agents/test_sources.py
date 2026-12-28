from datetime import datetime, timezone

import pytest

from sources import QUANTUM_KEYWORDS, _is_recent


@pytest.mark.parametrize("text, expected", [
    ("Below-threshold surface code memory on a 105-qubit processor", True),
    ("Logical qubits with neutral atoms", True),
    ("A QAOA benchmark on trapped-ion hardware", True),
    ("Qiskit 2.3 release notes", True),
    ("Fault-tolerant compilation of magic states", True),
    ("Bell inequality violation in a curved spacetime thought experiment", False),
    ("Quantum field theory of anyons in the continuum", False),
])
def test_quantum_keywords_keep_computing_items(text, expected):
    assert bool(QUANTUM_KEYWORDS.search(text)) is expected


@pytest.mark.parametrize("stamp, expected", [
    ((2026, 12, 20, 0, 0, 0), True),
    ((2026, 11, 1, 0, 0, 0), False),
    (None, False),
])
def test_is_recent(stamp, expected):
    now = datetime(2026, 12, 28, tzinfo=timezone.utc)
    entry = {"updated_parsed": stamp} if stamp else {}
    assert _is_recent(entry, 14, now) is expected
