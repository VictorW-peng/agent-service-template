import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
CLI = ROOT / "scripts/package_skill.py"
sys.path.insert(0, str(CLI.parent))
sys.path.insert(0, str(ROOT / "backend"))


@pytest.fixture
def source(tmp_path):
    folder = tmp_path / "metrology"
    folder.mkdir()
    (folder / "SKILL.md").write_text("---\nname: metrology\ndescription: Measure\n---\nUse limits.\n")
    return folder


def test_command_rejects_output_under_source(source):
    output = source / "releases/r1"
    result = subprocess.run([sys.executable, "-B", CLI, source, "--image", "unused", "--output", output],
                            capture_output=True, text=True)
    assert result.returncode != 0
    assert "overlap" in result.stderr
    assert not output.parent.exists()


def test_reject_existing_release_even_if_empty(tmp_path, source):
    release = tmp_path / "delivery"
    release.mkdir()
    result = subprocess.run([sys.executable, "-B", CLI, source, "--image", "unused", "--output", release],
                            capture_output=True, text=True)
    assert result.returncode != 0 and "already exists" in result.stderr
    assert list(release.iterdir()) == []


@pytest.fixture
def docker(monkeypatch):
    from app.framework.agentscope.skills.package import prepare

    calls = []
    monkeypatch.setattr("platform.system", lambda: "Linux")
    monkeypatch.setattr("sysconfig.get_config_var", lambda key: "cpython-313-x86_64-linux-gnu" if key == "SOABI" else None)

    def run(command, **kwargs):
        assert command[:2] == ["docker", "run"]
        calls.append(command)
        mount = command[command.index("--mount") + 1]
        stage = Path(mount.split("src=")[1].split(",")[0])
        prepare(stage)
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(subprocess, "run", run)
    return calls


def test_stages_only_deliverable_files(tmp_path, source, docker):
    from package_skill import main

    for item in ("vendor/fake", "skill-package.json", ".env", ".git/info", ".venv/test", "local/pyvenv.cfg",
                 "local/lib/site-packages/foo.py", "credentials.json", "build.env", "references/key.pem",
                 "scripts/__pycache__/code.pyc"):
        path = source / item
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(b"secret")
    files = {"references/limits.md": b"limit", "assets/template.xlsx": b"PK\xff\x00",
             "scripts/offset.py": b"raise RuntimeError('do not run')",
             "scripts/offset.schema.json": b'{"type":"object","additionalProperties":false}'}
    for item, data in files.items():
        path = source / item
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(data)
    output = tmp_path / "delivered/r1"
    main([str(source), "--image", "backend:local", "--output", str(output)])
    assert {f.relative_to(output).as_posix() for f in output.rglob("*") if f.is_file()} == {
        "SKILL.md", "skill-package.json", *files}
    for item, content in files.items():
        assert (output / item).read_bytes() == content
    command, = docker
    assert command[command.index("--network") + 1] == "none"
    assert command[command.index("--pull") + 1] == "never"
    assert command.count("--mount") == 1
    assert str(source) not in str(command)


def test_external_link_rejected_before_docker(source, tmp_path):
    sensitive = tmp_path / "passwords"
    sensitive.write_text("private")
    try:
        (source / "reference").symlink_to(sensitive)
    except OSError as exc:
        pytest.skip(f"cannot create symlinks: {exc}")
    result = subprocess.run([sys.executable, "-B", CLI, source, "--image", "unused",
                             "--output", tmp_path / "new"], capture_output=True, text=True)
    assert result.returncode != 0 and "unsafe" in result.stderr
    assert not (tmp_path / "new").exists()


@pytest.mark.parametrize(("file", "text"), [
    ("SKILL.md", "---\nname: ../bad\ndescription: OK\n---\nbody"),
    ("SKILL.md", "---\nname: a\ndescription: |\n  line\n  next\n---\nbody"),
    ("SKILL.md", "---\nname: x\nname: y\ndescription: text\n---\nbody"),
    ("SKILL.md", "---\nname: a\ndescription: OK\n---\n"),
    ("scripts/offset.py", "invalid !"),
    ("scripts/orphan.schema.json", "{}"),
    ("scripts/offset.schema.json", '{"type":"string"}'),
    ("scripts/offset.schema.json", '{"type":"object","additionalProperties":false,"$ref":"https://other"}'),
    ("scripts/offset.schema.json", '{"type":"object","type":"object","additionalProperties":false}'),
])
def test_invalid_declarations_leave_existing_delivery_untouched(source, tmp_path, docker, file, text):
    from package_skill import main

    (source / "scripts").mkdir()
    (source / "scripts/offset.py").write_text("pass")
    (source / file).write_text(text)
    old = tmp_path / "enabled.json"
    old.write_text("old")
    with pytest.raises(ValueError, match="SKILL.md|script|schema"):
        main([str(source), "--image", "backend:local", "--output", str(tmp_path / "r2")])
    assert old.read_text() == "old"
    assert set(tmp_path.iterdir()) == {source, old}


@pytest.mark.parametrize("line", ["--index-url https://unapproved", "pkg @ file:///outside", "../pkg",
                                  "-r other.txt", "https://unapproved/p.whl", "-e .", "pkg ; unknown"])
def test_reject_external_requirements(source, tmp_path, docker, line):
    from package_skill import main

    (source / "requirements.txt").write_text(line)
    with pytest.raises(ValueError, match="requirements.txt"):
        main([str(source), "--image", "backend:local", "--output", str(tmp_path / "r2")])
    assert set(tmp_path.iterdir()) == {source}


def test_manifest_validation_requires_private_transitive_files(source):
    from app.framework.agentscope.skills.package import target, verify_package

    verify_package(source, "metrology")
    (source / "requirements.txt").write_text("meter==1.0\n")
    with pytest.raises(ValueError):
        verify_package(source, "metrology")
    manifest = {"format": 1, "name": "metrology", "target": target(), "requirements": ["meter==1.0"],
                "distributions": {"meter": "1.0", "units": "1.0"}}
    receipt = source / "skill-package.json"
    receipt.write_text(json.dumps(manifest))
    vendor = source / "vendor"
    for name, requirement in (("meter", "Requires-Dist: units==1.0\n"), ("units", "")):
        info = vendor / f"{name}-1.0.dist-info"
        info.mkdir(parents=True)
        (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: 1.0\n{requirement}")
        (info / "RECORD").write_text(f"{name}.py,,\n{info.name}/METADATA,,\n{info.name}/RECORD,,\n")
        (vendor / f"{name}.py").write_text("pass")
    verify_package(source, "metrology")
    with pytest.raises(ValueError):
        verify_package(source, "another")
    receipt.write_text(json.dumps({**manifest, "target": {**manifest["target"], "abi": "other"}}))
    with pytest.raises(ValueError, match="target"):
        verify_package(source, "metrology")
    receipt.write_text(json.dumps(manifest))
    (vendor / "units.py").unlink()
    with pytest.raises(ValueError):
        verify_package(source, "metrology")
    (vendor / "units.py").write_text("pass")
    (vendor / "meter-1.0.dist-info/METADATA").write_text(
        "Metadata-Version: 2.1\nName: meter\nVersion: 1.0\nRequires-Dist: PyYAML\n")
    with pytest.raises(ValueError):
        verify_package(source, "metrology")


@pytest.mark.parametrize("option", ["--image=--privileged", "--image="])
def test_docker_options_cannot_be_passed_as_image(source, tmp_path, docker, option):
    from package_skill import main

    with pytest.raises(ValueError, match="image"):
        main([str(source), option, "--output", str(tmp_path / "delivery")])
    assert not docker


def test_incompatible_python_aborts_before_install(source, tmp_path, monkeypatch):
    from package_skill import main
    from app.framework.agentscope.skills.package import prepare

    monkeypatch.setattr("platform.system", lambda: "Linux")
    monkeypatch.setattr("sysconfig.get_config_var", lambda key: "cpython-313-x86_64-linux-gnu")
    monkeypatch.setenv("PIP_INDEX_URL", "https://approved.invalid/simple")
    (source / "requirements.txt").write_text("meter==1.0")

    def run(command, **kwargs):
        if command[0] == "docker":
            assert command[-1] == "https://approved.invalid/simple"
            mount = command[command.index("--mount") + 1]
            prepare(Path(mount.split("src=")[1].split(",")[0]), command[-1])
        assert "-c" in command
        return subprocess.CompletedProcess(command, 0, b'["Linux","aarch64","3.12","other"]')

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(ValueError, match="base Python"):
        main([str(source), "--image", "backend:local", "--output", str(tmp_path / "delivery")])
    assert set(tmp_path.iterdir()) == {source}
