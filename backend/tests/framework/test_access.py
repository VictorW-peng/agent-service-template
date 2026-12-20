import os
from dataclasses import replace
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.bootstrap import application
from app.main import create_app


class AccessTests(TestCase):
    def test_startup_requires_identity_before_opening_storage(self):
        def no_database():
            self.fail("opened storage before checking identity")

        with patch.dict(os.environ):
            os.environ.pop("AGENT_AUTH_MODE", None)
            for storage in ("", "postgresql+asyncpg://test.invalid/unused"):
                os.environ["POSTGRESQL_DATABASE_URL"] = storage
                with self.assertRaisesRegex(ValueError, "application.access"):
                    with TestClient(create_app(database=no_database)):
                        pass
            for mode in ("", "test", "Development"):
                os.environ["AGENT_AUTH_MODE"] = mode
                with self.assertRaisesRegex(ValueError, "AGENT_AUTH_MODE"):
                    with TestClient(create_app(database=no_database)):
                        pass

    def test_policy_declarations_checked_at_startup(self):
        from app.extensions import AccessPolicy

        async def resolve(request):
            return None

        async def decide(login, target):
            return None

        policy = AccessPolicy(resolve=resolve, decide=decide)
        for invalid in (True, replace(policy, resolve=decide), replace(policy, decide=resolve),
                        replace(policy, resolve=lambda request: None), replace(policy, decide=lambda *_: True)):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "application.access"):
                create_app(business=replace(application, access=invalid))
        business = replace(application, access=policy)
        with patch.dict(os.environ, AGENT_AUTH_MODE="required"):
            with self.assertRaisesRegex(ValueError, "debug_model_requests"):
                with TestClient(create_app(business=business, debug_model_requests=True)):
                    pass
            for key in ("AGENT_ACCESS_TIMEOUT_SECONDS", "AGENT_ACCESS_RECHECK_SECONDS"):
                with patch.dict(os.environ, {key: "inf"}), self.assertRaisesRegex(ValueError, key):
                    with TestClient(create_app(business=business)):
                        pass
