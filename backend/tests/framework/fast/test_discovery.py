import pytest

from app.framework.agentscope.discovery import Item, search


WAFER = Item("skill", "wafer-check", "按本地量测规范核对 A08 晶圆的偏移量、平均值和是否超限。")
DOCS = Item("tool", "lookup_docs", "Search LangGraph and LangChain documentation.")


def test_search_distinguishes_browsing_from_activation():
    items = [Item("tool", f"tool-{n}", "long " * 100) for n in reversed(range(7))]
    catalog = [WAFER, *items]
    args = {"mode": "list", "kind": "tool"}
    first, active = search(catalog, args)
    second, more = search(catalog[::-1], {**args, "page": 2})
    assert first["status"] == second["status"] == "listed"
    assert first["has_more"] and not second["has_more"]
    assert len(first["items"]) == 5
    assert not active and not more
    assert [i["name"] for i in first["items"] + second["items"]] == sorted(i.name for i in items)
    assert all(len(i["description"]) <= 160 for i in first["items"])


@pytest.mark.parametrize("query, expected", [
    (" ＷＡＦＥＲ－ＣＨＥＣＫ ", WAFER),
    ("你好，按本地规范核对 Ａ０８", WAFER),
    ("晶圆量测偏移", WAFER),
    ("查一下 LangGraph 的最新 API 文档", DOCS),
    (" LAngCHain   documentation ", DOCS),
])
def test_match_complete_name_or_task_without_returning_metadata(query, expected):
    assert search([WAFER, DOCS], {"mode": "find", "query": query}) == ({"status": "matched"}, [expected])


@pytest.mark.parametrize("query", ["A0", "A080", "LangG", "tes", "查询", "search", "check", "看看工具"])
def test_no_match_for_prefix_or_generic_action(query):
    assert search([WAFER, DOCS], {"mode": "find", "query": query}) == ({"status": "not_found"}, [])


def test_ambiguous_alternatives_require_clarification():
    same = Item("tool", WAFER.name.upper(), "核对 A08 晶圆")
    other = Item("skill", "wafer-manual", "核对 A08 晶圆")
    args = {"mode": "find", "query": WAFER.name}
    items = [other, WAFER, same]
    for query in (WAFER.name, "核对 A08 晶圆"):
        result, active = search(items, {**args, "query": query})
        assert result["status"] == "ambiguous" and not active
        assert 2 <= len(result["items"]) <= 3
    assert search(items, {**args, "kind": "skill"}) == ({"status": "matched"}, [WAFER])


def test_named_method_takes_priority_over_cross_references():
    other = Item("skill", "wafer-check-r2", "Alternative to wafer-check for A08")
    args = {"mode": "find", "query": "用 wafer-check 核对 A08"}
    assert search([WAFER, other], args) == ({"status": "matched"}, [WAFER])


def test_public_service_purpose_is_searchable_but_generic_action_cannot_resolve_a_tie():
    status = Item("tool", "status", "lookup", "设备状态")
    assert search([status], {"mode": "find", "query": "查询设备状态"})[1] == [status]
    alternatives = [Item("tool", "one", "查询 晶圆"), Item("tool", "two", "晶圆")]
    result, active = search(alternatives, {"mode": "find", "query": "查询 晶圆"})
    assert result["status"] == "ambiguous" and not active


def test_complementary_matches_are_bounded_and_stable():
    items = [Item("tool", f"lookup_{n}", f"read sensor{n}") for n in range(5)]
    args = {"mode": "find", "query": "sensor4 sensor3 sensor2 sensor1 sensor0"}
    assert search(items[::-1], args) == search(items, args) == ({"status": "matched"}, items[:3])


@pytest.mark.parametrize("args", [
    {}, {"mode": "bad"}, {"mode": "list", "kind": None}, {"mode": "list", "page": True},
    {"mode": "list", "page": 0}, {"mode": "list", "query": "wafer-check"},
    {"mode": "find", "query": " "}, {"mode": "find", "query": []},
    {"mode": "find", "query": "A08", "page": 2}, {"mode": "find", "query": "A08", "user": "abc"},
])
def test_invalid_requests_do_not_disclose_catalog(args):
    assert search([WAFER, DOCS], args) == ({"status": "unavailable"}, [])
