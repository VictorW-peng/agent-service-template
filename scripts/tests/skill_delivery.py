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
