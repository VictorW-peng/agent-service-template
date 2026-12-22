"""Read-only discovery over the caller's already filtered public metadata."""
import re
import unicodedata
from dataclasses import dataclass

from agentscope.permission import PermissionBehavior, PermissionDecision
from agentscope.tool import ToolBase


PAGE_SIZE = 5
MAX_CANDIDATES = 3


class SearchKnowledge(ToolBase):
    name = "search_knowledge"
    is_read_only = True
    is_concurrency_safe = False

    def __init__(self, libraries):
        super().__init__()
        self.description = self.describe(libraries)
        self.input_schema = {
            "type": "object", "additionalProperties": False, "required": ["query"],
            "properties": {
                "query": {"type": "string", "minLength": 1, "maxLength": 16000},
                "libraries": {"type": "array", "items": {"type": "string", "enum": list(libraries)}},
            },
        }

    @staticmethod
    def describe(libraries):
        return "检索知识库中的设备手册、规范和操作规程，可选库：" + "、".join(libraries)

    @property
    def libraries(self):
        return tuple(self.input_schema["properties"]["libraries"]["items"]["enum"])

    async def check_permissions(self, tool_input, context):
        return PermissionDecision(PermissionBehavior.ALLOW, "Check knowledge scope at dispatch")


class DiscoverCapabilities(ToolBase):
    name = "discover_capabilities"
    description = ("需外部事实、专业规程或操作时用 find，query 填任务对象和动作或完整名称，命中后下一步选用。"
                   "仅在用户询问能力时用 list 分页浏览，不激活。")
    is_read_only = True
    is_concurrency_safe = True
    input_schema = {
        "type": "object", "additionalProperties": False, "required": ["mode"],
        "properties": {
            "mode": {"type": "string", "enum": ["find", "list"]},
            "kind": {"type": "string", "enum": ["tool", "skill"]},
            "query": {"type": "string", "minLength": 1, "description": "仅 find 必填"},
            "page": {"type": "integer", "minimum": 1, "description": "仅 list，从 1 开始"},
        },
    }

    async def check_permissions(self, tool_input, context):
        return PermissionDecision(PermissionBehavior.ALLOW, "Private capability discovery")


@dataclass(frozen=True)
class Item:
    kind: str
    name: str
    description: str
    purpose: str = ""


def normalize(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def _summary(item):
    text = " ".join(item.description.split())
    return {"kind": item.kind, "name": item.name, "description": text[:160]}


# Adjacent Han characters form search terms without a segmentation service.
# Latin words and object identifiers stay whole, so A08 cannot match A080.
_WORDS = re.compile(r"[\u3400-\u9fff]+|[^\W_\u3400-\u9fff]+")
_IDENTIFIERS = re.compile(r"[a-z0-9_]+(?:[.:-][a-z0-9_]+)*")
_GENERIC = frozenset("""
    查找 查询 搜索 检索 帮我 需要 数据 工具 信息 方法 技能 说明 查看 获取 检查 核对 分析 测试 最新 使用
    a an the and in on to for of by is with me my please help use using tool tools skill skills
    find search lookup look up check query get show read list fetch retrieve test data information latest
""".split())


def _terms(text):
    terms = set()
    for word in _WORDS.findall(text):
        if "\u3400" <= word[0] <= "\u9fff":
            terms.update(word[i:i + 2] for i in range(len(word) - 1))
        elif len(word) > 1:
            terms.add(word)
    return terms


def _matches(items, query):
    exact = [item for item in items if normalize(item.name) == query]
    if exact:
        return exact, len(exact) > 1

    # Preserve complete names embedded in prose before splitting compound
    # identifiers into words. A description mentioning a name is not a tie.
    identifiers = set(_IDENTIFIERS.findall(query)) - _GENERIC
    named = [item for item in items if normalize(item.name) in identifiers]
    if named:
        return named, len({normalize(item.name) for item in named}) < len(named)

    wanted = _terms(query)
    ranked = []
    for item in items:
        overlap = wanted & _terms(normalize(" ".join((item.name, item.description, item.purpose))))
        specific = overlap - _GENERIC
        if specific:
            ranked.append((item, frozenset(specific)))
    ranked.sort(key=lambda row: len(row[1]), reverse=True)

    # Keep complementary matches. Two alternatives supported by the same
    # evidence need clarification even if the first three slots are full.
    covered = set()
    evidence = {}
    for item, key in ranked:
        if key in evidence:
            return [evidence[key], item], True
        if len(evidence) < MAX_CANDIDATES and key - covered:
            evidence[key] = item
            covered.update(key)
    return list(evidence.values()), False


def search(items: list[Item], args: dict) -> tuple[dict, list[Item]]:
    """Only the second return value may be used to offer capabilities."""
    if not isinstance(args, dict) or ("kind" in args and args["kind"] not in ("tool", "skill")):
        return {"status": "unavailable"}, []
    kind = args.get("kind")
    catalog = sorted((i for i in items if not kind or i.kind == kind),
                     key=lambda i: (i.kind, normalize(i.name), i.name))
    if args.get("mode") == "list":
        page = args.get("page", 1)
        if args.keys() - {"mode", "kind", "page"} or type(page) is not int or page < 1:
            return {"status": "unavailable"}, []
        start = (page - 1) * PAGE_SIZE
        end = start + PAGE_SIZE
        return {"status": "listed", "items": [_summary(i) for i in catalog[start:end]],
                "has_more": end < len(catalog)}, []

    query = args.get("query")
    if (args.get("mode") != "find" or args.keys() - {"mode", "kind", "query"}
            or not isinstance(query, str) or not query.strip()):
        return {"status": "unavailable"}, []
    candidates, ambiguous = _matches(catalog, normalize(query))
    if not candidates:
        return {"status": "not_found"}, []
    if ambiguous:
        return {"status": "ambiguous", "items": [_summary(i) for i in candidates[:MAX_CANDIDATES]]}, []
    return {"status": "matched"}, candidates[:MAX_CANDIDATES]
