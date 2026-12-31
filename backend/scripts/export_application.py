"""Export the light application's HTTP contract offline, without starting the assistant."""
import argparse
import json
import os
import sys
from pathlib import Path

from fastapi import FastAPI


def application_schema(scope="application"):
    from app.business.light import build_router, load_settings

    # No deployed settings are needed for a template snapshot. Use the selected ID for a derived project.
    env = {
        "AGENT_LIGHT_ENABLED": "true", "AGENT_AUTH_MODE": "required", "AGENT_BRIDGE_ENABLED": "false",
        "AGENT_API_PREFIX": "/api/agent", "AGENT_ID": os.getenv("AGENT_ID", "").strip() or "agent",
        "APP_ENV": os.getenv("APP_ENV") or "local", "AUTH_WEB_ORIGINS": "https://export.invalid",
        "AUTH_LOGIN_MODE": "local", "AUTH_COOKIE_PATH": "/api",
    }
    if scope == "xinjing":
        from app.business.light import build_xinjing_router

        env.update(AUTH_LOGIN_MODE="xinjing", XJ_ENTRY_ENABLED="false", XJ_FIRST_VISIT="pending")
        build_router = build_xinjing_router
    from app.business.light_extensions import query

    settings = load_settings(env, query=query)
    app = FastAPI(title="Light Application", servers=[{"url": "/api"}])
    app.include_router(build_router(settings))
    schema = app.openapi()
    # Match PY1's application schema for credentials handled by the route before body validation.
    components = schema["components"]
    components["securitySchemes"] = {
        "Cookie": {"type": "apiKey", "in": "cookie", "name": settings.cookie_name},
        "Bearer": {"type": "http", "scheme": "bearer"},
    }
    models = components["schemas"]
    if scope == "application":
        token_type = models["ApiLogin"]["properties"]["token_type"]
        token_type["enum"] = [token_type.pop("const")]
    for methods in schema["paths"].values():
        for method, operation in methods.items():
            name = operation["operationId"]
            responses = operation["responses"]
            responses.pop("422", None)
            operation["security"] = [] if name in ("login", "xinjingEntry") else [{"Cookie": []}, {"Bearer": []}]
            if name == "xinjingIdentities":
                ids = next(p["schema"] for p in operation["parameters"] if p["name"] == "member_ids")
                if "anyOf" in ids:
                    ids.update(next(item for item in ids.pop("anyOf") if item["type"] == "array"))
            if method != "get":
                operation.setdefault("parameters", []).extend([
                    {"name": "X-App-Client", "in": "header", "description": "网页必传，Bearer 禁用",
                     "schema": {"type": "string", "enum": ["browser"]}},
                    {"name": "Origin", "in": "header", "description": "网页必传，精确匹配",
                     "schema": {"type": "string"}},
                ])
            if name in ("login", "logout"):
                responses["200" if name == "login" else "204"]["headers"] = {
                    "Set-Cookie": {"description": "网页签发或清除 HttpOnly Cookie", "schema": {"type": "string"}}
                }
            if name == "login":
                result = responses["200"]["content"]["application/json"]["schema"]
                result["oneOf"] = result.pop("anyOf")
    for unused in ("HTTPValidationError", "ValidationError"):
        models.pop(unused, None)
    return schema


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--scope", choices=("application", "xinjing"), default="application")
    args = parser.parse_args(argv)
    target = args.output
    data = json.dumps(application_schema(args.scope), sort_keys=True, ensure_ascii=False, indent=2)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(data + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    # Importing the business package in this CLI must never activate a deployment's clients.
    from app.framework.config.environment import CONFIG_KEYS
    selected = os.getenv("AGENT_ID", "").strip() or "agent"
    for key in CONFIG_KEYS | {"APP_ENV_FILE", "FIRST_ADMIN_FILE"}:
        os.environ.pop(key, None)
    os.environ.update(AGENT_ID=selected, PYTHON_DOTENV_DISABLED="1", AGENT_LIGHT_ENABLED="false", AGENT_BRIDGE_ENABLED="false")
    main()
