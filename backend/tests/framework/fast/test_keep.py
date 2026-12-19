import pytest
from app.extensions import Keep, ToolResultRule
from app.framework.retention import extract, RetentionFailed


def test_keep_same_row_and_original_types():
    keep = Keep(scope="object", each="/a~1b", fields=("/v", "/~0"), evidence=("/id",))
    rule = ToolResultRule(retain=(keep,))
    data = {"a/b": [{"v": -1.25, "~": None, "id": "01"}]}
    assert extract(rule.retain, data, None) == []
    assert extract(rule.retain, {"a/b": []}, {}) == []
    row, = extract(rule.retain, data, {})
    assert row["fields"] == {"/v": -1.25, "/~0": None}
    assert row["evidence"] == {"/id": "01"}
    with pytest.raises(RetentionFailed):
        extract(rule.retain, {"a/b": [{}]}, {})


@pytest.mark.parametrize("paths", [(), ("/-",), ("/x/-1",), ("*",), ("/x~2",), ("", "")])
def test_invalid_paths(paths):
    with pytest.raises(ValueError):
        Keep(scope="session", fields=paths)
