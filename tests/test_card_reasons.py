"""The decisions card shows every reason an appliance is on for as on."""
import pathlib
import re

from ems_core.const import DECISION_REASONS

_ROOT = pathlib.Path(__file__).resolve().parent.parent
_INTEGRATION = _ROOT / "custom_components" / "energy_management_system"


def test_no_reason_for_being_on_is_drawn_as_off():
    const = (_INTEGRATION / "ems_core" / "const.py").read_text(encoding="utf-8")
    on = set(re.findall(r'^REASON_\w+ = "(\w+)"\s+# on:', const, re.M))
    assert on and on <= set(DECISION_REASONS)
    card = (_INTEGRATION / "www" / "ems-more-cards.js").read_text(encoding="utf-8")
    listed = set(re.findall(
        r'"(\w+)"', re.search(r"ON_REASONS = new Set\(\[(.*?)\]\)", card, re.S).group(1)
    ))
    assert on - listed == set()
