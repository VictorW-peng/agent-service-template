from dataclasses import replace
from unittest import TestCase

from fastapi import APIRouter
from fastapi.testclient import TestClient

from app.bootstrap import application
from app.main import create_app


class BusinessRoutesTests(TestCase):
    def test_business_route_with_standard_name_is_namespaced(self):
        router = APIRouter()

        @router.get("/sessions")
        async def sessions():
            return ["business"]

        app = create_app(business=replace(application, router=router))
        client = TestClient(app)
        self.assertEqual(client.get("/api/business/sessions").json(), ["business"])
        self.assertEqual(client.get("/api/business/missing").status_code, 404)

    def test_business_database_error_still_maps_to_safe_response(self):
        from sqlalchemy.exc import SQLAlchemyError

        router = APIRouter()

        @router.get("/report")
        async def report():
            raise SQLAlchemyError("private")

        client = TestClient(create_app(business=replace(application, router=router)))
        response = client.get("/api/business/report")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"detail": "数据库暂时不可用。"})
