import pytest
from tests.unit.test_row_coverage import line

from omniocr.fusion.align import align_page
from omniocr.fusion.arbitrate import arbitrate


@pytest.mark.parametrize(
    "number,name,transcript,merge",
    [
        ("11", "Consulting services", "11 Consulting services", True),
        ("6", "软件许可", "6软件许可", True),
        ("6", "软件许可", "66软件许可", False),
        ("6", "软件许可", "6软件许可 17", False),
        ("1", "200.00", "1200.00", False),
        ("6", "软件许可", "6软件授权", False),
    ],
)
def test_only_complete_number_and_label_are_shared(number, name, transcript, merge):
    cells = [line("num", number, 10, 46, 100, 150), line("label", name, 120, 380, 100, 150)]
    row = line("row", transcript, 15, 375, 113, 136)
    groups = align_page(0, {"E10": cells, "E09": [row]})
    assert sum(m.merged for r in groups for m in r.members) == (2 if merge else 0)
    if merge:
        assert all(arbitrate(group).support == 1 for group in groups)
