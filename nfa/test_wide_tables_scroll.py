#!/usr/bin/env python3
"""A report table wider than the page must stay reachable.

The section around a table hides what sticks out (overflow:hidden, for its
round corners).  A table whose columns grow with their content is then cut
at the right edge on a small screen or with long device names, unless the
frame directly around it scrolls.
"""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
FRAME = re.compile(r"^\s*\.(section-content(?:-table)?)\s*\{+([^}]*)\}+", re.M)
GROWING = {
    "html/timeline.html": "section-content",
    "nfa/bgp_analyzer.py": "section-content-table",
    "nfa/duplicate_analyzer.py": "section-content",
    "nfa/link_flap_analyzer.py": "section-content-table",
    "nfa/process_config_drift_data.py": "section-content",
    "nfa/process_fabric_check_data.py": "section-content",
    "nfa/process_routes_data.py": "section-content",
}


@pytest.mark.parametrize("path,frame", sorted(GROWING.items()))
def test_the_frame_of_a_growing_table_scrolls_sideways(path, frame):
    source = (ROOT / path).read_text(encoding="utf-8")
    rules = dict(FRAME.findall(source))
    assert re.search(r"overflow-x:\s*auto", rules[frame]), rules
    # The table sits directly in that frame.
    assert re.search(r'<div class="%s">\s*<table' % frame, source)
