"""Mutable login and grants for two users on the same test server."""
from app.extensions import AccessPolicy, Login, Permit, Principal


class TestAccess:
    __test__ = False

    def __init__(self):
        self.denied = set()
        self.calls = []
        self.resolutions = 0
        self.policy = AccessPolicy(resolve=self.resolve, decide=self.decide)

    @staticmethod
    def headers(user_id):
        return {"Authorization": f"Bearer delegated-{user_id}"}

    async def resolve(self, request):
        self.resolutions += 1
        for user_id in ("alice", "bob"):
            if (request.cookies.get("session") == f"web-{user_id}"
                    or request.headers.get("Authorization") == self.headers(user_id)["Authorization"]):
                return Login(principal=Principal(user_id=user_id), session_ref=f"ref-{user_id}")
        return None

    async def decide(self, login, target):
        self.calls.append((login, target))
        if (login.principal.user_id, target.kind) not in self.denied:
            return Permit(public=target.kind in ("data", "object", "tool"))
        return None
