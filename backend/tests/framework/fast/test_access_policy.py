from dataclasses import FrozenInstanceError, replace
from unittest import IsolatedAsyncioTestCase

from app.framework.runtime.access import Access
from app.framework.runtime.contracts import AccessTarget, Permit
from app.framework.runtime.errors import AccessDenied, AccessUnavailable


class PolicyTests(IsolatedAsyncioTestCase):
    async def test_permission_applies_only_to_the_bound_target(self):
        target = AccessTarget(app_id="a", kind="tool", arguments={"items": [1]}, context={"x": 2})
        allowed = Permit(scope_ref="internal", delegation="secret")
        decision = allowed

        async def decide(login, checked):
            checked.arguments["items"].append(3)
            checked.context.clear()
            return decision

        access = Access.development("a", decide=decide)
        self.assertEqual(await access.require(target), allowed)
        self.assertNotIn("secret", repr(allowed))
        self.assertEqual(target.arguments, {"items": [1]})
        self.assertEqual(target.context, {"x": 2})
        with self.assertRaises(FrozenInstanceError):
            access.principal.user_id = "replacement"
        with self.assertRaises(AccessDenied):
            await access.require(replace(target, app_id="b"))
        for decision in (None, Permit()):
            with self.assertRaises(AccessDenied):
                await access.require(target)
        for decision in (True, Permit(public=1), Permit(scope_ref=" "), Permit(public=True, scope_ref="x"),
                         Permit(public=True, delegation="secret")):
            with self.assertRaises(AccessUnavailable):
                await access.require(target)
        decision = Permit(public=True)
        self.assertEqual(await access.require(target), decision)
