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

    async def test_reuse_is_all_or_nothing_and_has_one_deadline(self):
        mode = "grant"

        async def decide(login, target):
            if target.kind == "reuse":
                if mode == "deny" and target.scope_ref == "B":
                    return None
                if mode == "stall":
                    await asyncio.Event().wait()
                return Permit()
            if target.kind == "data":
                return Permit(scope_ref=target.arguments["id"])
            return Permit()

        def start(rid):
            return for_run(Access.development("app", decide=decide, timeout=0.1),
                           session_id="s", run_id=rid, context=None, permit=None)

        original = start("before")
        for device in ("A", "B"):
            await original.require("data", ("query",), initiator="business", arguments={"id": device})
        run = start("after")
        mode = "deny"
        self.assertFalse(await run.adopt(original.sources, available=lambda source: True))
        self.assertEqual(run.sources, ())
        mode = "grant"
        self.assertTrue(await run.adopt(original.sources, available=lambda source: True))
        self.assertEqual(run.sources, original.sources)
        mode = "stall"
        with self.assertRaises(AccessUnavailable):
            await run.recheck()
        with self.assertRaises(AccessUnavailable):
            run.check_active()

    async def test_late_scope_and_reuse_decisions_are_terminal(self):
        import time

        mode = None

        async def decide(login, target):
            if target.kind == mode:
                time.sleep(0.05)
            if target.kind == "data":
                return Permit(scope_ref="original")
            return Permit()

        def start(run_id):
            return for_run(Access.development("app", decide=decide, timeout=0.03),
                           session_id="s", run_id=run_id, context=None, permit=None)

        original = start("r1")
        await original.require("data", ("lookup",), initiator="business", arguments={})
        mode = "data"
        with self.assertRaises(AccessUnavailable):
            await original.recheck()
        mode = "reuse"
        follow = start("r2")
        with self.assertRaises(AccessUnavailable):
            await follow.adopt(original.sources, available=lambda source: True)
        self.assertFalse(follow.sources)
        with self.assertRaises(AccessUnavailable):
            follow.check_active()
