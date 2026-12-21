"""Opt-in offline delivery test. Uses only a local backend image and disposable SQLite."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import uuid

from skill_delivery import write_wheel

BACKEND = os.environ.get("SKILL_TEST_IMAGE")


@unittest.skipUnless(BACKEND, "requires a local backend image")
class SkillDeployment(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.site = Path(temp.name)
        self.skills = self.site / "skills"
        self.project = "skill-" + uuid.uuid4().hex[:12]
        self.config = "compose.yaml"
        shutil.copy2(self.config, self.site)
        (self.site / ".env").write_text(
            f"BACKEND_IMAGE={BACKEND}\nAPP_ENV=local\nBACKEND_PORT=0\nBIND_ADDRESS=127.0.0.1\n")
        (self.site / ".env.local").write_text(
            "AGENT_AUTH_MODE=development\n"
            "OPENAI_MODEL=test\nOPENAI_API_KEY=test\nOPENAI_BASE_URL=http://127.0.0.1:18743/v1\n"
            "POSTGRESQL_DATABASE_URL=\nPIP_NO_INDEX=1\nPYTHONDONTWRITEBYTECODE=1\n")
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("COMPOSE_") and k not in
                    {"APP_ENV", "BACKEND_IMAGE", "BACKEND_PORT", "BIND_ADDRESS"}}
        self.addCleanup(self.compose, "down", "--volumes")

    def command(self, *args):
        return ["docker", "compose", "-p", self.project, "-f", self.config, *args]

    def compose(self, *args):
        return subprocess.check_output(self.command(*args),
                                       cwd=self.site, env=self.env, text=True, timeout=120).strip()

    def start(self):
        self.compose("config", "--quiet")
        self.compose("up", "-d", "--no-build", "--pull", "never", "--wait")
        for probe in ("image_probe.py", "skill_probe.py"):
            self.compose("cp", str(Path(__file__).with_name(probe).resolve()), "app:/tmp/" + probe)

    def package(self, name, version, *, prelude=""):
        source = self.site / f"source-{name}-{version}"
        (source / "scripts").mkdir(parents=True)
        (source / "SKILL.md").write_text(f"---\nname: {name}\ndescription: Measure\n---\nbody-{version}")
        (source / "guide.md").write_text(f"guide-{version}")
        (source / "assets").mkdir()
        (source / "assets/report.tpl").write_text(f"template-{version}")
        (source / "scripts/measure.py").write_text(
            prelude + "import json, meter\nfrom pathlib import Path\n"
            "template = (Path(__file__).parents[1] / 'assets/report.tpl').read_text()\n"
            f"print(json.dumps({{'model': template + '/script-{version}/' + meter.read()}}))")
        (source / "requirements.txt").write_text("meter==1.0")
        wheels = source.with_name("wheels-" + source.name)
        wheels.mkdir()
        write_wheel(wheels, "meter", "import idna\ndef read(): return 'dependency-' + idna.__version__",
                    f"Requires-Dist: idna=={version}\n")
        write_wheel(wheels, "idna", f"__version__ = '{version}'", version=version)
        output = self.site / "delivery" / name / version
        subprocess.run([sys.executable, "-B", "scripts/package_skill.py", source, "--image", BACKEND,
                        "--wheelhouse", wheels, "--output", output], check=True, timeout=120)
        shutil.copytree(output, self.skills / name / version)

    def enable(self, **versions):
        entries = [dict(name=k, release=v, allow_scripts=True) for k, v in versions.items()]
        new = self.skills / "enabled.next.json"
        new.write_text(json.dumps({"skills": entries}))
        new.replace(self.skills / "enabled.json")

    def check_turn(self, skill="", version="", *, switch=None, failure=""):
        args = json.dumps([skill, version, bool(switch), failure])
        command = self.command("exec", "-T", "app", ".venv/bin/python", "-B", "/tmp/skill_probe.py", args)
        with subprocess.Popen(command, cwd=self.site, env=self.env, text=True, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE) as probe:
            if switch:
                self.assertEqual(probe.stdout.readline().strip(), "selected")
                self.enable(**switch)
            output, _ = probe.communicate("continue\n" if switch else None, timeout=45)
            self.assertEqual(probe.returncode, 0, output)
            return output.strip()

    def identity(self):
        ids = self.compose("ps", "-q").splitlines()
        self.assertEqual(len(ids), 1)
        containers = json.loads(subprocess.check_output(["docker", "inspect", *ids]))
        return sorted((c["Id"], c["Image"], c["RestartCount"], c["State"]["StartedAt"]) for c in containers)

    def check_failure(self, release, reason, message, skill="metrology"):
        self.enable(**{skill: release}, diagnosis="1.0")
        run_id = self.check_turn(skill, "1.0", failure=message)
        self.assertRegex(self.compose("logs", "--no-color", "app"),
                         rf"run={run_id} .*skill={skill} reason={reason}")

    def check_damaged_releases(self):
        # Another enabled Skill provides the same wheel. The backend also has idna.
        self.compose("exec", "-T", "app", ".venv/bin/python", "-B", "-c", "import idna")
        for release in ("file", "transitive", "machine", "abi"):
            folder = self.skills / "metrology" / release
            shutil.copytree(self.site / "delivery/metrology/1.0", folder)
            if release == "file":
                (folder / "vendor/meter.py").unlink()
            elif release == "transitive":
                (folder / "vendor/idna.py").unlink()
                shutil.rmtree(folder / "vendor/idna-1.0.dist-info")
            else:
                manifest = folder / "skill-package.json"
                data = json.loads(manifest.read_text())
                data["target"][release] = "incompatible"
                manifest.write_text(json.dumps(data))
                self.check_failure(release, "incompatible_target", "环境不兼容")
                continue
            self.check_failure(release, "invalid_package", "依赖或清单不完整")
            self.check_turn("diagnosis", "1.0")

        self.package("native", "1.0", prelude="import ctypes\nctypes.CDLL('libmissing_skill_test.so')\n")
        self.check_failure("1.0", "execution_failed", "脚本执行失败", skill="native")

    def test_offline_deployment(self):
        self.start()
        self.check_turn()
        # Recreate the service before switching to an isolated Docker network.
        self.compose("down")
        self.package("metrology", "1.0")
        self.enable(metrology="1.0")
        (self.site / "mount.yaml").write_text(json.dumps({
            "services": {"app": {
                "environment": {"AGENT_SKILLS_DIR": "/service/skills"},
                "volumes": ["./skills:/service/skills:ro"],
            }},
        }))
        config = json.loads(self.compose("-f", "mount.yaml", "config", "--format", "json"))
        config["networks"]["default"]["internal"] = True
        self.config = "docker-compose.yaml"
        (self.site / self.config).write_text(json.dumps(config))
        self.start()
        identity = self.identity()
        self.compose("exec", "-T", "app", "sh", "-ec",
                     "touch /service/workspace/writable && ! touch /service/skills/blocked")
        self.check_turn("metrology", "1.0")
        self.package("diagnosis", "1.0")
        self.package("metrology", "2.0")
        self.enable(metrology="1.0", diagnosis="1.0")
        self.check_turn("metrology", "1.0", switch={"metrology": "2.0", "diagnosis": "1.0"})
        self.check_turn("metrology", "2.0")
        self.check_turn("diagnosis", "1.0")
        self.check_turn("metrology", "2.0")
        self.enable()
        self.check_turn()
        self.enable(metrology="1.0")
        self.check_turn("metrology", "1.0")
        (self.skills / "metrology/1.0").rename(self.site / "retired")
        self.check_turn()
        self.check_damaged_releases()
        self.assertEqual(self.identity(), identity)
        diff = subprocess.check_output(["docker", "diff", self.compose("ps", "-q", "app")], text=True)
        self.assertNotIn("/service/backend/.venv", diff)
