import asyncio
import unittest

from app.framework.runtime.run_access import authorize_object, for_run
from app.framework.runtime.access import Access
from app.framework.runtime.contracts import Permit
from app.framework.runtime.errors import AccessDenied, AccessUnavailable


class RunPermissions(unittest.IsolatedAsyncioTestCase):
    async def test_recheck_tracks_actual_object_and_never_reopens(self):
        seen = []
        allowed = True

        async def decide(login, target):
            if target.kind != "object":
                return Permit()
            seen.append((target.source, target.context["id"], target.run_id))
            target.context.clear()
            if allowed:
                return Permit(scope_ref="device")

        access = Access.development("app", decide=decide)
        context = {"id": "A08"}
        permit = await authorize_object(access, context, object_type="Equipment")
        run = for_run(access, session_id="sid", run_id="rid", context=context,
                      object_type="Equipment", permit=permit)
        context.clear()
        allowed = False
        with self.assertRaises(AccessDenied):
            await run.recheck()
        self.assertEqual(seen, [(("Equipment",), "A08", None), (("Equipment",), "A08", "rid")])
        allowed = True
        with self.assertRaises(AccessDenied):
            run.check_active()

    async def test_new_denial_is_local_but_a_fault_or_lost_scope_is_terminal(self):
        permissions = {"A08": "rows:1-10"}

        async def decide(login, target):
            if target.kind != "data":
                return Permit()
            device = target.arguments["id"]
            if device == "fault":
                raise RuntimeError("secret")
            if device in permissions:
                return Permit(scope_ref=permissions[device], delegation="token")

        def start():
            return for_run(Access.development("app", decide=decide), session_id="s", run_id="r",
                           context=None, permit=None)

        async def read(run, device):
            return await run.require("data", ("lookup",), initiator="business", arguments={"id": device})

        run = start()
        with self.assertRaises(AccessDenied):
            await read(run, "B09")
        self.assertEqual((await read(run, "A08")).delegation, "token")
        self.assertNotIn("token", str(run.sources))
        self.assertNotIn("A08", str(run.sources))
        permissions["A08"] = "rows:1-5"
        with self.assertRaises(AccessDenied):
            await run.recheck()
        other = start()
        with self.assertRaises(AccessUnavailable):
            await read(other, "fault")
        with self.assertRaises(AccessUnavailable):
            await read(other, "A08")
