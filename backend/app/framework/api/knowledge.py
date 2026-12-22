"""Read-only knowledge administration and owner-scoped document access."""
from urllib.parse import parse_qsl, unquote, urlsplit

from fastapi import APIRouter, HTTPException, Request

from ..knowledge.weknora import LibraryResult
from ..runtime.access import Access, access_timeout, covers_knowledge
from ..runtime.contracts import AccessTarget, Documents
from ..runtime.errors import AccessDenied, AccessUnavailable, Missing
from .schemas import KnowledgeTrial

api = APIRouter()


def _valid_entry(url, knowledge):
    """Catch accidental credential disclosure. The resolver owns destination trust and authorization."""
    if type(url) is not str or not url.isprintable() or " " in url or "\\" in url:
        return False
    try:
        parts = urlsplit(url)
        if (parts.scheme not in ("http", "https") or not parts.hostname
                or parts.username is not None or parts.port == 0):
            return False
    except ValueError:
        return False
    if knowledge.contains_key(url) or knowledge.contains_key(unquote(url)):
        return False
    protected = {"authorization", "token", "accesstoken", "apikey", "xapikey", "sig", "signature",
                 "xamzsignature", "password", "secret"}
    for section in (parts.query, parts.fragment.split("?", 1)[-1]):
        for key, _ in parse_qsl(section, keep_blank_values=True):
            if key.lower().replace("_", "").replace("-", "") in protected:
                return False
    return True


@api.get("/runs/{rid}/citations/{number}/original")
async def original(request: Request, rid: str, number: int):
    if request.query_params or await request.body():
        raise HTTPException(422, "请求参数无效。")
    state, access = request.app.state, request.state.access
    source, origin = await state.runs.for_access(access).history.original(rid, number)
    knowledge = state.knowledge
    if knowledge is None or state.open_original is None:
        raise Missing
    binding = knowledge.config.libraries.get(source.library)
    if binding is None or binding.id != origin["library_id"] or knowledge.config.base_url != origin["instance"]:
        raise Missing

    async def require_document():
        if knowledge.status(source.library) != "enabled":
            raise Missing
        scope = await access.knowledge_scope(binding.id, source.library)
        if not covers_knowledge(scope, Documents(frozenset({source.document_id}))):
            raise AccessDenied

    await require_document()
    try:
        async with access_timeout(access.timeout):
            url = await state.open_original(access.login, source)
    except PermissionError:
        raise AccessDenied from None
    except Exception:
        raise AccessUnavailable from None
    if not _valid_entry(url, knowledge):
        raise Missing
    # Resolving the entry can involve a separate document service.
    await require_document()
    return {"url": url}


async def manage(request: Request) -> Access:
    access = request.state.access
    await access.require(AccessTarget(app_id=access.owner.app_id, kind="knowledge_manage"))
    if request.query_params:
        raise HTTPException(422, "请求参数无效。")
    return access


async def _directory(request: Request, *, check: bool):
    access = await manage(request)
    if await request.body():
        raise HTTPException(422, "请求参数无效。")
    knowledge = request.app.state.knowledge
    if knowledge is None:
        return {"status": "disabled"}
    result, directory = await knowledge.directory()
    if result != "ok":
        return {"status": result}
    if check:
        bindings = []
        for name, binding in knowledge.config.libraries.items():
            status = knowledge.status(name)
            if status != "enabled" and await access.knowledge_scope(binding.id, name):
                bindings.append({"library": name, "status": status})
        return {"status": "ok", "bindings": bindings}

    items = []
    for library_id, title, name in directory:
        if await access.knowledge_scope(library_id, name):
            item = {"id": library_id, "name": title}
            if name is not None:
                item.update(library=name, status=knowledge.status(name))
            items.append(item)
    return {"status": "ok", "libraries": items}


@api.post("/knowledge/check")
async def check(request: Request):
    return await _directory(request, check=True)


@api.get("/knowledge/libraries")
async def libraries(request: Request):
    return await _directory(request, check=False)


@api.post("/knowledge/test")
async def trial(request: Request, body: KnowledgeTrial):
    access = await manage(request)
    knowledge = request.app.state.knowledge
    if knowledge is None:
        return {"status": "disabled"}
    bindings = knowledge.config.libraries
    selected = bindings.keys() if body.libraries is None else set(body.libraries)
    if not selected <= bindings.keys():
        raise HTTPException(422, "请求参数无效。")
    pending = {}
    for name, binding in bindings.items():
        if name not in selected:
            continue
        try:
            scope = await access.knowledge_scope(binding.id, name)
        except AccessUnavailable:
            pending[name] = None, LibraryResult("access_unavailable")
            continue
        result = await knowledge.search(name, body.query, scope) if scope else LibraryResult("denied")
        pending[name] = scope, result

    results = {}
    for name, (scope, result) in pending.items():
        if scope:
            try:
                current = await access.knowledge_scope(bindings[name].id, name)
                if not covers_knowledge(current, scope):
                    result = LibraryResult("denied")
            except AccessUnavailable:
                result = LibraryResult("access_unavailable")
        results[name] = result
    return _preview(knowledge.config, results)


def _preview(config, results):
    outcomes, items = [], []
    remaining = config.max_total_chars
    for name, result in results.items():
        outcome = dict(status=result.status, truncated=result.truncated)
        if result.status not in ("denied", "access_unavailable"):
            outcome["library"] = name
        outcomes.append(outcome)
        for chunk in result.chunks:
            if not remaining or len(items) == config.match_count:
                outcome["truncated"] = True
                break
            text = chunk.text[:min(remaining, config.max_chunk_chars)]
            if len(text) < len(chunk.text):
                outcome["truncated"] = True
            items.append(dict(text=text, source=chunk.source.public()))
            remaining -= len(text)
    return dict(outcomes=outcomes, items=items)
