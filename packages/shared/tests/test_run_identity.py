import pytest

from shared.run_identity import template_revision


def test_revision_is_stable_but_covers_evidence_and_policy():
    original = {"steps": [{"name": "检查", "ok_criteria": "到位"}], "release_policy": {"completion_check_required": True}}
    reordered = dict(reversed(list(original.items())))
    assert template_revision(original) == template_revision(reordered)
    changed = {**original, "release_policy": {"completion_check_required": False}}
    assert template_revision(original) != template_revision(changed)
    changed = {**original, "steps": [{"name": "检查", "ok_criteria": "另一判据"}]}
    assert template_revision(original) != template_revision(changed)


@pytest.mark.parametrize("snapshot", [{}, None, {"threshold": float("nan")}])
def test_revision_rejects_invalid_snapshot(snapshot):
    with pytest.raises(ValueError):
        template_revision(snapshot)
