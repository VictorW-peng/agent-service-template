import ast
import sys
import unittest
from importlib.util import resolve_name
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


class ImportPolicy(unittest.TestCase):
    def test_framework_cannot_load_business(self):
        self.assertEqual(
            violations("app/framework/api/app.py", "from ... import business as b"),
            ["app/framework/api/app.py:1 -> app.business"],
        )

    def test_dependency_matrix(self):
        for file, text in [
            ("app/bootstrap.py", "from .business import application"),
            ("app/extensions.py", "from .framework.config.settings import selected_environment"),
            ("app/extensions.py", "from .framework.config.environment import validate_bridge"),
            ("app/serve.py", "from .bootstrap import create_app"),
            ("app/framework/knowledge/config.py", "from ..config import paths"),
            ("app/framework/knowledge/run.py", "from ..runtime.contracts import Documents"),
            ("app/framework/api/knowledge.py", "from ..knowledge.weknora import WeKnora"),
            ("app/framework/agentscope/service.py", "from ..knowledge.run import RunKnowledge"),
            ("app/framework/prompts/loader.py", "from ..config import paths"),
            ("app/framework/prompts/declarations.py", "from ..runtime.errors import valid_public_text"),
            ("app/framework/integrations/errors.py", "from ..runtime.errors import valid_public_text"),
            ("app/framework/integrations/policy.py", "from ..config.environment import resolve_shutdown_timeout"),
            ("app/framework/extensions.py", "from .prompts.declarations import BusinessPrompts"),
            ("app/framework/extensions.py", "from .integrations import ExecutionPolicy"),
            ("app/framework/extensions.py", "from .mcp_service.declarations import ExposedMCPTool"),
            ("app/framework/mcp_service/declarations.py", "from ..integrations import ResultMeta"),
            ("app/framework/mcp_service/config.py", "from ..config.environment import resolve_server_listener"),
            ("app/framework/mcp_service/nacos_publisher.py", "from ..tools import mcp_transport"),
            ("app/framework/api/app.py", "from ..integrations.resources import AppResources"),
            ("app/framework/api/app.py", "from ..mcp_service import MCPServiceHandle"),
            ("app/framework/db/mcp_store.py", "from ..mcp_service.store import InboundAuditRecord"),
            ("app/framework/agentscope/service.py", "from ..integrations.policy import ExecutionPolicy"),
            ("app/framework/agentscope/context/prompt.py", "from ...prompts.loader import compile_prompts"),
            ("app/business/agent.py", "from agentscope.agent import Agent\nfrom app.extensions import BusinessPrompts, Run"),
            ("tests/business/test_agent.py", "from app.main import app, create_app"),
            ("tests/business/test_agent.py", "from support.runs import replay"),
            ("tests/business/fast/test_agent.py", "from support.runs import replay"),
            ("app/framework/db/alembic/versions/0003_run_context.py", "from app.framework.db.errors import DatabaseStartupError"),
        ]:
            with self.subTest(file=file):
                self.assertEqual(violations(file, text), [])
        for file, text in [
            ("app/framework/runtime/runs.py", "from ..db import store"),
            ("app/framework/runtime/runs.py", "import pydantic as p"),
            ("app/framework/tools/catalog.py", "import agentscope"),
            ("app/framework/knowledge/run.py", "import agentscope"),
            ("app/framework/knowledge/run.py", "import fastapi"),
            ("app/framework/knowledge/run.py", "from ..db import store"),
            ("app/framework/knowledge/run.py", "from ..api import knowledge"),
            ("app/framework/knowledge/run.py", "from ..agentscope import service"),
            ("app/framework/knowledge/run.py", "from ..runtime import runs"),
            ("app/framework/knowledge/run.py", "from ...business import application"),
            ("app/framework/prompts/loader.py", "import agentscope"),
            ("app/framework/prompts/loader.py", "import fastapi"),
            ("app/framework/prompts/loader.py", "from ..extensions import BusinessApp"),
            ("app/framework/prompts/loader.py", "from ..agentscope import service"),
            ("app/framework/prompts/loader.py", "from ..db import store"),
            ("app/framework/prompts/loader.py", "from ...business import application"),
            ("app/framework/integrations/errors.py", "import agentscope"),
            ("app/framework/integrations/errors.py", "import fastapi"),
            ("app/framework/integrations/errors.py", "import starlette"),
            ("app/framework/integrations/errors.py", "import sqlalchemy"),
            ("app/framework/integrations/errors.py", "import alembic"),
            ("app/framework/integrations/errors.py", "import mcp"),
            ("app/framework/integrations/resources.py", "from ..extensions import BusinessApp"),
            ("app/framework/integrations/resources.py", "from ..api import app"),
            ("app/framework/integrations/resources.py", "from ..agentscope import service"),
            ("app/framework/integrations/resources.py", "from ..db import store"),
            ("app/framework/integrations/resources.py", "from ..runtime import runs"),
            ("app/framework/integrations/resources.py", "from ...business import application"),
            ("app/framework/mcp_service/declarations.py", "import agentscope"),
            ("app/framework/mcp_service/declarations.py", "import fastapi"),
            ("app/framework/mcp_service/declarations.py", "import starlette"),
            ("app/framework/mcp_service/declarations.py", "import sqlalchemy"),
            ("app/framework/mcp_service/declarations.py", "import alembic"),
            ("app/framework/mcp_service/declarations.py", "import mcp"),
            ("app/framework/mcp_service/store.py", "import agentscope"),
            ("app/framework/mcp_service/store.py", "import fastapi"),
            ("app/framework/mcp_service/store.py", "import starlette"),
            ("app/framework/mcp_service/store.py", "import sqlalchemy"),
            ("app/framework/mcp_service/store.py", "import alembic"),
            ("app/framework/mcp_service/store.py", "import mcp"),
            ("app/framework/mcp_service/server.py", "import agentscope"),
            ("app/framework/mcp_service/server.py", "import sqlalchemy"),
            ("app/framework/mcp_service/server.py", "import alembic"),
            ("app/framework/mcp_service/pipeline.py", "from ..db import mcp_store"),
            ("app/framework/mcp_service/pipeline.py", "from ..agentscope import service"),
            ("app/framework/mcp_service/pipeline.py", "from ..extensions import BusinessApp"),
            ("app/framework/mcp_service/pipeline.py", "from ...business import application"),
            ("app/framework/extensions.py", "from .mcp_service import config"),
            ("app/framework/db/mcp_store.py", "from ..mcp_service import config"),
            ("app/framework/config/settings.py", "from ..integrations import ExecutionPolicy"),
            ("app/business/agent.py", "from app.framework.integrations import ExecutionPolicy"),
            ("app/business/agent.py", "import examples.equipment_integration"),
            ("app/business/agent.py", "from examples import equipment_integration"),
            ("app/business/agent.py", "import importlib\nimportlib.import_module('examples.equipment_integration')"),
            ("app/framework/extensions.py", "from .prompts import loader"),
            ("app/framework/extensions.py", "from .agentscope.context import prompt"),
            ("app/framework/extensions.py", "from .config import paths"),
            ("app/framework/db/store.py", "from app.db.errors import DatabaseStartupError"),
            ("app/framework/db/alembic/versions/0003_run_context.py", "from app.db.errors import DatabaseStartupError"),
            ("app/framework/api/app.py", "from ..db import store"),
            ("app/business/agent.py", "from app.main import create_app"),
            ("app/extensions.py", "from .framework.config.settings import bind_environment"),
            ("app/extensions.py", "from .framework.config.environment import load_environment"),
            ("app/serve.py", "from .business import application"),
            ("tests/business/test_agent.py", "from app.main import private"),
            ("app/business/agent.py", "from ..framework import extensions"),
            ("tests/business/test_agent.py", "from framework import test_runs"),
            ("tests/business/test_agent.py", "from ..framework import test_runs"),
            ("tests/business/fast/test_agent.py", "from ...framework.fast import test_runtime"),
            ("tests/framework/test_agent.py", "import examples.demo"),
        ]:
            with self.subTest(file=file, text=text):
                self.assertTrue(violations(file, text))

    def test_literal_dynamic_imports(self):
        for text in [
            "import importlib as lib\nlib.import_module('..business', __package__)",
            "from importlib import import_module as load\nload('app.business')",
            "importlib.import_module(name='app.business')",
            "importlib.import_module('.business', package='app')",
            "from importlib import import_module as load\nload(package='app', name='.business')",
            "__import__('app.business')",
            "__import__('business', globals(), level=2)",
            "__import__('', globals(), locals(), ('business',), 2)",
            "from builtins import __import__ as load\nload('app.business')",
            "import builtins as b\nb.__import__('business', globals(), None, (), 2)",
        ]:
            with self.subTest(text=text):
                self.assertEqual(violations("app/framework/extensions.py", text),
                                 [f"app/framework/extensions.py:{len(text.splitlines())} -> app.business"])

    def test_repository(self):
        errors = []
        for folder in ("app", "tests"):
            self.assertTrue((ROOT / folder).is_dir(), ROOT / folder)
            for path in sorted((ROOT / folder).rglob("*.py")):
                errors.extend(violations(path.relative_to(ROOT).as_posix(), path.read_text("utf-8-sig")))
        self.assertFalse(errors, "\n".join(errors))

    def test_default_business_application_registers_no_example_assets(self):
        from app.business import application

        self.assertIsNone(application.resources)
        self.assertEqual(application.local_tools, ())
        self.assertIsNone(application.router)
        self.assertEqual(application.exposed_mcp_tools, ())
        self.assertIsNone(application.mcp_receipt_provider)
        self.assertIsNone(application.mcp_delegation_verifier)
        source = (ROOT / "app/business/agent.py").read_text("utf-8-sig")
        self.assertNotIn("equipment", source.lower())
        self.assertNotIn("examples", source.lower())
        env_example = (ROOT / ".env.example").read_text("utf-8-sig").splitlines()
        self.assertIn("AGENT_MCP_SERVICE_ENABLED=false", env_example)


def dynamic_loaders(nodes):
    modules = {"builtins": "__import__", "importlib": "import_module"}
    loaders = {f"{module}.{name}": name for module, name in modules.items()}
    loaders["__import__"] = "__import__"
    for node in nodes:
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name in modules:
                    name = modules[alias.name]
                    loaders[f"{alias.asname or alias.name}.{name}"] = name
        elif isinstance(node, ast.ImportFrom) and not node.level and node.module in modules:
            name = modules[node.module]
            loaders.update({a.asname or name: name for a in node.names if a.name == name})
    return loaders


def dynamic_targets(call, loader, package):
    keywords = {arg.arg: arg.value for arg in call.keywords}

    def argument(index, key):
        return call.args[index] if len(call.args) > index else keywords.get(key)

    name = argument(0, "name")
    if not isinstance(name, ast.Constant) or not isinstance(name.value, str):
        return []
    if loader == "import_module":
        anchor = argument(1, "package")
        return [resolve_name(name.value, anchor.value if isinstance(anchor, ast.Constant) else package)]

    # __import__(name, globals, locals, fromlist, level) uses the caller's package.
    level = argument(4, "level")
    depth = level.value if isinstance(level, ast.Constant) and isinstance(level.value, int) else 0
    base = resolve_name("." * depth + name.value, package)
    members = argument(3, "fromlist")
    if isinstance(members, (ast.Tuple, ast.List)):
        names = [item.value for item in members.elts if isinstance(item, ast.Constant) and isinstance(item.value, str)]
        if names:
            return [f"{base}.{member}" for member in names]
    return [base]


def violations(file, text):
    package = ".".join(Path(file).parent.parts)
    errors = []
    nodes = list(ast.walk(ast.parse(text, file)))
    loaders = dynamic_loaders(nodes)
    for node in nodes:
        if isinstance(node, ast.ImportFrom):
            base = resolve_name("." * node.level + (node.module or ""), package)
            targets = [f"{base}.{alias.name}" for alias in node.names]
        elif isinstance(node, ast.Import):
            targets = [alias.name for alias in node.names]
        elif isinstance(node, ast.Call) and (loader := loaders.get(ast.unparse(node.func))):
            targets = dynamic_targets(node, loader, package)
        else:
            continue
        for target in targets:
            if not allowed(file, target):
                errors.append(f"{file}:{node.lineno} -> {target}")
    return errors


def under(target, *roots):
    return any(target == root or target.startswith(root + ".") for root in roots)


CONTRACTS = ("runtime.contracts", "runtime.errors")
DEPENDENCIES = {
    "runtime": (),
    "config": (),
    "integrations": (*CONTRACTS, "config"),
    "prompts": (*CONTRACTS, "config"),
    "mcp_service": (*CONTRACTS, "config", "integrations", "tools"),
    "extensions": (*CONTRACTS, "db.declarations", "prompts.declarations", "integrations", "mcp_service.declarations"),
    "knowledge": (*CONTRACTS, "config"),
    "api": ("runtime", "extensions", "knowledge", "integrations", "mcp_service"),
    "agentscope": (*CONTRACTS, "extensions", "tools", "config", "knowledge", "prompts", "integrations"),
    "tools": ("config",),
    "db": (*CONTRACTS, "config", "mcp_service.store"),
    "outputs": ("runtime", "extensions"),
}


def allowed(file, target):
    if under(target, "examples", "app.examples", "tests.examples"):
        return False
    if file.startswith("tests/"):
        if not file.startswith("tests/business/"):
            return True
        if target in ("app.main.app", "app.main.create_app"):
            return True
        if under(target, "framework", "tests.framework"):
            return False
    elif under(target, "tests", "support", "framework"):
        return False

    if file.startswith("app/framework/runtime/") and target.partition(".")[0] in sys.stdlib_module_names:
        return True
    if not under(target, "app"):
        if file.startswith("app/framework/integrations/"):
            return not under(target, "agentscope", "fastapi", "starlette", "sqlalchemy", "alembic", "mcp")
        if file in ("app/framework/mcp_service/declarations.py", "app/framework/mcp_service/store.py"):
            return not under(target, "agentscope", "fastapi", "starlette", "sqlalchemy", "alembic", "mcp")
        if file.startswith("app/framework/mcp_service/"):
            return not under(target, "agentscope", "sqlalchemy", "alembic")
        if file.startswith(("app/framework/knowledge/", "app/framework/prompts/")):
            return not under(target, "agentscope", "fastapi", "starlette", "sqlalchemy", "alembic")
        if file.startswith(("app/framework/api/", "app/framework/tools/", "app/framework/db/")):
            return not under(target, "agentscope")
        return not file.startswith("app/framework/runtime/")

    if file.startswith(("app/business/", "tests/business/")):
        return under(target, "app.extensions", "app.business")
    if file == "app/startup.py":
        return under(target, "app.bootstrap", "app.framework.config", "app.framework.db")
    if file == "app/bootstrap.py":
        return under(target, "app.framework", "app.business")
    if file in ("app/migrate.py", "app/bootstrap_admin.py"):
        return under(target, "app.startup")
    if file in ("app/main.py", "app/serve.py"):
        return under(target, "app.bootstrap")
    if file == "app/extensions.py":
        return under(target, "app.framework.extensions") or target in {
            "app.framework.config.settings.selected_environment",
            "app.framework.config.environment.validate_bridge",
        }
    if not file.startswith("app/framework/") or not target.startswith("app.framework."):
        return False
    layer = file.split("/")[2].removesuffix(".py")
    return under(target.removeprefix("app.framework."), layer, *DEPENDENCIES.get(layer, ()))
