import json
import runpy
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
CLI = ROOT / "scripts/package_skill.py"
sys.path.insert(0, str(CLI.parent))
sys.path.insert(0, str(ROOT))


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


def test_packager_reads_index_from_its_mount(tmp_path, source, monkeypatch):
    mount = tmp_path / "agent"
    (mount / "scripts").mkdir(parents=True)
    cli = shutil.copy(CLI, mount / "scripts")
    shutil.copy(CLI.with_name("package_sources.py"), mount / "scripts")
    (mount / "uv.toml").write_text('[[index]]\nurl = "https://index.lan/simple"\ndefault = true\n')
    (source / "requirements.txt").write_text("meter==1.0")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PIP_INDEX_URL", raising=False)
    monkeypatch.setenv("NPM_CONFIG_REGISTRY", "unused")
    monkeypatch.setattr(sys, "argv", [str(cli), str(source), "--image", "local", "--output", "out"])

    def docker(command):
        assert command[:2] == ["docker", "run"]
        assert command[-1] == "https://index.lan/simple"
        stage = Path(command[command.index("--mount") + 1].split("src=")[1].split(",")[0])
        (stage / "skill-package.json").write_text("{}")
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(subprocess, "run", docker)
    runpy.run_path(str(cli), run_name="__main__")
    assert Path("out/skill-package.json").is_file()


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


@pytest.mark.parametrize("link", ["symlink", "hardlink"])
def test_external_link_rejected_before_docker(source, tmp_path, link):
    from app.framework.agentscope.skills.files import inspect_path

    sensitive = tmp_path / "passwords"
    sensitive.write_text("private")
    entry = source / "reference"
    if link == "hardlink":
        entry.hardlink_to(sensitive)
    else:
        try:
            entry.symlink_to(sensitive)
        except OSError as exc:
            pytest.skip(f"cannot create symlinks: {exc}")
    with pytest.raises(ValueError):
        inspect_path(entry)
    result = subprocess.run([sys.executable, "-B", CLI, source, "--image", "unused",
                             "--output", tmp_path / "new"], capture_output=True, text=True)
    assert result.returncode != 0 and "unsafe" in result.stderr
    assert not (tmp_path / "new").exists()
    assert sensitive.read_text() == "private" and entry.samefile(sensitive)


def test_reparse_point_is_never_copied():
    import stat
    from types import SimpleNamespace
    from package_skill import check_entry
    from app.framework.agentscope.skills.files import inspect_path

    info = SimpleNamespace(st_mode=stat.S_IFREG, st_nlink=1, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
    entry = SimpleNamespace(lstat=lambda: info)
    for check in (check_entry, inspect_path):
        with pytest.raises(ValueError):
            check(entry)


@pytest.mark.parametrize("dialect", ["04", "06", "07", "2019-09", "2020-12"])
def test_script_root_reference_must_preserve_closed_schema(source, tmp_path, docker, dialect):
    from package_skill import main
    from app.framework.agentscope.skills.package import script_validator

    legacy = len(dialect) == 2
    uri = (f"http://json-schema.org/draft-{dialect}/schema#" if legacy else
           f"https://json-schema.org/draft/{dialect}/schema")
    script = source / "scripts/offset.py"
    script.parent.mkdir()
    script.write_text("pass")
    script.with_suffix(".schema.json").write_text(json.dumps({
        "$schema": uri, "$ref": "#/definitions/open", "definitions": {"open": {"type": "object"}},
        "type": "object", "properties": {"value": {"type": "integer"}}, "additionalProperties": False}))
    output = tmp_path / "r1"
    options = [str(source), "--image", "backend:local", "--output", str(output)]
    if legacy:
        with pytest.raises(ValueError, match="schema"):
            main(options)
        assert not output.exists()
    else:
        main(options)
        validator = script_validator(output / "scripts/offset.py")
        assert validator.is_valid({"value": 1})
        assert not validator.is_valid({"extra": 1})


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
    from app.framework.agentscope.skills.package import _manifest, verify_package

    verify_package(source, "metrology")
    (source / "requirements.txt").write_text("meter==1.0\n")
    with pytest.raises(ValueError):
        verify_package(source, "metrology")
    receipt = source / "skill-package.json"
    vendor = source / "vendor"
    for name, requirement in (("meter", "Requires-Dist: units==1.0\n"), ("units", "")):
        info = vendor / f"{name}-1.0.dist-info"
        info.mkdir(parents=True)
        (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: 1.0\n{requirement}")
        (info / "RECORD").write_text(f"{name}.py,,\n{info.name}/METADATA,,\n{info.name}/RECORD,,\n")
        (vendor / f"{name}.py").write_text("pass")
    manifest = _manifest(source, "metrology", ["meter==1.0"])
    assert manifest["distributions"] == {"meter": "1.0", "units": "1.0"}
    assert manifest["files"]["units.py"] == 4
    receipt.write_text(json.dumps(manifest))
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
    record = vendor / "units-1.0.dist-info/RECORD"
    original = record.read_text()
    record.write_text(original.removeprefix("units.py,,\n"))
    with pytest.raises(ValueError, match="manifest"):
        verify_package(source, "metrology")
    record.write_text(original)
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
