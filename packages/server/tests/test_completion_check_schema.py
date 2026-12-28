"""完工检验结果契约测试。"""

import pytest
from pydantic import ValidationError

from src.schemas.completion_check import CompletionCheckCreate, CompletionCheckStats


def test_review_result_is_supported_for_gray_zone():
    record = CompletionCheckCreate(workorder_id=1, result="REVIEW")
    stats = CompletionCheckStats(review_count=2)

    assert record.result == "REVIEW"
    assert stats.review_count == 2


def test_unknown_completion_result_is_rejected():
    with pytest.raises(ValidationError):
        CompletionCheckCreate(workorder_id=1, result="UNKNOWN")


@pytest.mark.parametrize("items,defects", [([], ""), ([{"name": "齐全", "passed": "true"}], ""),
    ([{"name": "齐全", "passed": True, "result": "NG"}], ""),
    ([{"name": "齐全", "passed": True}], "缺件")])
def test_pass_rejects_missing_or_conflicting_evidence(items, defects):
    with pytest.raises(ValidationError):
        CompletionCheckCreate(workorder_id=1, result="PASS", check_items=items, defects=defects)
