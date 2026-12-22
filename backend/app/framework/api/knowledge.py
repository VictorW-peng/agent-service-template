"""Read-only knowledge administration under the service's existing access policy."""
from fastapi import APIRouter, HTTPException, Request

from ..knowledge.weknora import LibraryResult
from ..runtime.access import Access, covers_knowledge
from ..runtime.contracts import AccessTarget
from ..runtime.errors import AccessUnavailable
from .schemas import KnowledgeTrial

api = APIRouter(prefix="/knowledge")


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


@api.post("/check")
async def check(request: Request):
    return await _directory(request, check=True)


@api.get("/libraries")
async def libraries(request: Request):
    return await _directory(request, check=False)


@api.post("/test")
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
