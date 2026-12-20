import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
import zipfile


def write_wheel(folder, name, body, requires="", *, version="1.0"):
    info = f"{name}-{version}.dist-info"
    with zipfile.ZipFile(folder / f"{name}-{version}-py3-none-any.whl", "w") as wheel:
        wheel.writestr(name + ".py", body)
        wheel.writestr(f"{info}/WHEEL", "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n")
        wheel.writestr(f"{info}/METADATA", f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n{requires}")
        files = [*wheel.namelist(), f"{info}/RECORD"]
        wheel.writestr(f"{info}/RECORD", "".join(f"{item},,\n" for item in files))


def check_index_sources():
    """Run both endpoints inside one network-disabled backend container."""
    from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread
    from app.framework.agentscope.skills.package import prepare

    class Index(SimpleHTTPRequestHandler):
        redirect = False

        def do_GET(self):
            self.server.requests.append(self.path)
            if self.redirect and self.path == "/simple/units/":
                self.send_response(302)
                self.send_header("Location", external_url)
                self.end_headers()
                return
            super().do_GET()

        def log_message(self, *args):
            pass

    with TemporaryDirectory() as directory:
        root = Path(directory)
        wheels = root / "wheels"
        wheels.mkdir()
        write_wheel(wheels, "units", "value = 42")
        meter = root / "simple/meter"
        units = root / "simple/units"
        meter.mkdir(parents=True)
        units.mkdir()
        wheel = "/wheels/units-1.0-py3-none-any.whl"

        def handler(*args):
            return Index(*args, directory=directory)

        with ThreadingHTTPServer(("127.0.0.1", 0), handler) as approved, \
                ThreadingHTTPServer(("127.0.0.1", 0), handler) as external:
            for server in (approved, external):
                server.requests = []
                Thread(target=server.serve_forever, daemon=True).start()
            origin = f"http://127.0.0.1:{approved.server_port}"
            index = origin + "/simple"
            external_url = f"http://127.0.0.1:{external.server_port}{wheel}"
            for case in ("ordinary", "direct", "same_origin_direct", "link", "redirect"):
                approved.requests.clear()
                Index.redirect = case == "redirect"
                dependency = {"direct": f"units @ {external_url}",
                              "same_origin_direct": f"units @ {origin}{wheel}"}.get(case, "units==1.0")
                write_wheel(meter, "meter", "import units", f"Requires-Dist: {dependency}\n")
                target = external_url if case == "link" else wheel
                (units / "index.html").write_text(f'<a href="{target}">units</a>')
                source = root / case
                source.mkdir()
                (source / "SKILL.md").write_text("---\nname: meter\ndescription: Measure\n---\nUse limits.\n")
                (source / "requirements.txt").write_text("meter==1.0")
                if case == "ordinary":
                    prepare(source, index)
                    assert (source / "vendor/units.py").read_text() == "value = 42"
                    assert wheel in approved.requests
                else:
                    with unittest.TestCase().assertRaisesRegex(ValueError, "installation failed"):
                        prepare(source, index)
                    assert wheel not in approved.requests, (case, approved.requests)
                    assert not (source / "skill-package.json").exists()
                assert any(r.endswith("meter-1.0-py3-none-any.whl") for r in approved.requests)
                if case in ("link", "redirect"):
                    assert "/simple/units/" in approved.requests
                assert not external.requests, (case, external.requests)
            for server in (approved, external):
                server.shutdown()


@unittest.skipUnless(os.environ.get("SKILL_TEST_IMAGE"), "requires a local backend image")
class SkillDelivery(unittest.TestCase):
    def setUp(self):
        self.image = os.environ["SKILL_TEST_IMAGE"]
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / "metrology"
        self.source.mkdir()
        (self.source / "SKILL.md").write_text("---\nname: metrology\ndescription: Measure\n---\nUse limits.\n")
        self.output = self.root / "release/r1"

    def build(self, *options):
        subprocess.run([sys.executable, "-B", "scripts/package_skill.py", self.source, "--image", self.image,
                        "--output", self.output, *options], check=True)
        shutil.rmtree(self.source)
        manifest = json.loads((self.output / "skill-package.json").read_text())
        self.assertEqual(manifest["name"], "metrology")
        self.assertEqual(manifest["target"]["system"], "Linux")
        self.assertEqual(manifest["target"]["python"], "3.13")
        self.assertTrue(manifest["target"]["machine"] and manifest["target"]["abi"])
        return manifest

    def run_in_image(self, code):
        code = ("from pathlib import Path; import sys; sys.path.append('/service/backend'); "
                "from app.framework.agentscope.skills.package import verify_package; "
                "verify_package(Path('/skill'), 'metrology'); " + code)
        result = subprocess.run(["docker", "run", "--rm", "--pull", "never", "--network", "none",
                                 "--mount", f"type=bind,src={self.output},dst=/skill,readonly",
                                 "--entrypoint", ".venv/bin/python", self.image, "-I", "-B", "-c", code],
                                check=True, text=True, stdout=subprocess.PIPE)
        return result.stdout.strip()

    def test_instructions(self):
        self.assertEqual(self.build()["distributions"], {})
        self.assertEqual(self.run_in_image("print(open('/skill/SKILL.md').readlines()[-1])"), "Use limits.")

    def test_link_escape(self):
        (self.source / "escape").symlink_to("/etc/hosts")
        result = subprocess.run([sys.executable, "-B", "scripts/package_skill.py", self.source, "--image", self.image,
                                 "--output", self.output], capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unsafe", result.stderr)
        self.assertEqual(list(self.output.parent.iterdir()), [])

    def test_backend_script_and_assets(self):
        scripts = self.source / "scripts"
        scripts.mkdir()
        (self.source / "assets").mkdir()
        (self.source / "assets/report.xlsx").write_bytes(b"PK\xff\x00")
        (scripts / "measure.schema.json").write_text('{"type":"object","additionalProperties":false}')
        (scripts / "measure.py").write_text(
            "import json, yaml\nfrom pathlib import Path\n"
            "p = Path(__file__).parents[1]\n"
            "assert p.joinpath('assets/report.xlsx').read_bytes() == b'PK\\xff\\x00'\n"
            "print(json.dumps({'model': yaml.safe_load('42')}))\n"
        )
        self.assertEqual(self.build()["distributions"], {})
        self.assertEqual(json.loads(self.run_in_image("import runpy; runpy.run_path('/skill/scripts/measure.py')")),
                         {"model": 42})

    def test_wheelhouse(self):
        wheels = self.root / "wheels"
        wheels.mkdir()
        write_wheel(wheels, "meter", "import units\ndef double(x): return units.scale(x, 2)",
                    "Requires-Dist: units==1.0\n")
        write_wheel(wheels, "units", "def scale(x, factor): return x * factor")
        (self.source / "requirements.txt").write_text("meter==1.0  # pinned\n")
        manifest = self.build("--wheelhouse", wheels)
        self.assertEqual(manifest["requirements"], ["meter==1.0"])
        self.assertEqual(manifest["distributions"], {"meter": "1.0", "units": "1.0"})
        self.assertEqual(self.run_in_image(
            "import sys; sys.path.insert(0, '/skill/vendor'); import meter, units; "
            "assert units.__file__.startswith('/skill/vendor/'); print(meter.double(21))"), "42")

    def test_index_sources(self):
        subprocess.run(["docker", "run", "--rm", "--pull", "never", "--network", "none",
                        "--mount", f"type=bind,src={Path(__file__).resolve()},dst=/tmp/skill_delivery.py,readonly",
                        "--entrypoint", ".venv/bin/python", self.image, "-B", "-c",
                        "import sys; sys.path.append('/tmp'); from skill_delivery import check_index_sources; "
                        "check_index_sources()"], check=True, timeout=60)

    @unittest.skipUnless(os.environ.get("SKILL_TEST_INDEX") == "1", "requires approved package index")
    def test_approved_index(self):
        (self.source / "requirements.txt").write_text("openpyxl==3.1.5\n")
        manifest = self.build()
        self.assertEqual(manifest["distributions"]["openpyxl"], "3.1.5")
        self.assertIn("et-xmlfile", manifest["distributions"])
        self.assertEqual(self.run_in_image(
            "import sys, io; sys.path.insert(0, '/skill/vendor'); import openpyxl, et_xmlfile; "
            "assert et_xmlfile.__file__.startswith('/skill/vendor/'); "
            "file=io.BytesIO(); openpyxl.Workbook().save(file); print(file.getvalue().startswith(b'PK'))"), "True")

    def test_failure_cleans_only_staging(self):
        wheels = self.root / "wheels"
        wheels.mkdir()
        self.output.parent.mkdir()
        old = self.output.parent / "r0"
        old.mkdir()
        (old / "SKILL.md").write_text("old")
        enabled = self.output.parent / "enabled.json"
        enabled.write_text("previous")
        for line, stage in [("missing==1", "target wheels"), ("-r external.txt", "requirements.txt")]:
            with self.subTest(line=line):
                (self.source / "requirements.txt").write_text(line)
                result = subprocess.run(
                    [sys.executable, "-B", "scripts/package_skill.py", self.source, "--image", self.image,
                     "--output", self.output, "--wheelhouse", wheels],
                    env={**os.environ, "PIP_INDEX_URL": "invalid"}, capture_output=True, text=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(stage, result.stderr)
                self.assertNotIn("Traceback", result.stderr)
                self.assertEqual(set(self.output.parent.iterdir()), {old, enabled})
                self.assertEqual((old / "SKILL.md").read_text(), "old")
                self.assertEqual(enabled.read_text(), "previous")
