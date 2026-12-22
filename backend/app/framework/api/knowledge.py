"""Read-only knowledge administration under the service's existing access policy."""
from fastapi import APIRouter, HTTPException, Request

from ..runtime.access import Access
from ..runtime.contracts import AccessTarget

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
