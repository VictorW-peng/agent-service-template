from pathlib import Path

from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException


class AgentSite(StaticFiles):
    async def get_response(self, path, scope):
        parts = Path(path).parts
        if parts[:1] == ("api",):
            raise HTTPException(404)
        try:
            return await super().get_response(path, scope)
        except HTTPException as error:
            if error.status_code != 404 or Path(path).suffix or parts[:1] == ("assets",):
                raise
            return await super().get_response("index.html", scope)
