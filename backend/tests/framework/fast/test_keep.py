import pytest
from app.extensions import Keep, ToolResultRule
from app.framework.agentscope.context.retention import extract, RetentionFailed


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


def test_only_complete_model_values_must_have_required_fields():
    from app.extensions import ToolResultRule
    from app.framework.agentscope.results import ResultBudget, project
    import asyncio

    async def count(messages, tools):
        return len(messages[0].get_text_content())

    def measure(raw, chars=None):
        rule = ToolResultRule(model=lambda run, value: value, public="same", model_max_chars=chars)
        return asyncio.run(project(rule, None, raw, ResultBudget("test", 50, count)))

    for result in (measure("text", 1), measure("x" * 80), measure({"v": "x" * 80}),
                   measure({"v": 1}, 3), measure(None)):
        assert not result.model_complete
        assert result.model_value is None
    assert measure("text", 1).ok
    assert not measure({"v": 1}, 3).ok
    raw = {"v": [-1, None]}
    result = measure(raw)
    raw["v"].clear()
    assert result.model_complete
    assert result.model_value == {"v": [-1, None]}
    result.public.output["v"].clear()
    assert result.model_value == {"v": [-1, None]}
    result.model_value["v"].clear()
    assert result.model_value == {"v": [-1, None]}
