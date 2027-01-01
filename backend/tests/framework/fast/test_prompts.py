"""Fast rule tests for prompt template rendering, path safety, and prompt bundle validation."""
from dataclasses import FrozenInstanceError, replace
from pathlib import Path

import pytest
import yaml
from agentscope.agent import ContextConfig
from agentscope.app.storage import AgentData

from app.extensions import Branding, BusinessApp, BusinessPrompts
from app.framework.agentscope.context.prompt import compile_business_prompts
from app.framework.config.paths import APP, BUSINESS_PROMPTS_ROOT
from app.framework.prompts.bundle import (
    PromptBuildContext,
    PromptBundleError,
    PromptBudgetExceeded,
    validate_prompt_bundle,
)
from app.framework.prompts.loader import (
    FRAMEWORK_TEMPLATE_SCHEMA,
    PROMPTS_ROOT,
    load_framework_templates,
)
from app.framework.prompts.manager import PromptManager
from app.framework.prompts.template import (
    read_prompt_file,
    render_template,
    template_placeholders,
    validate_prompt_path,
)
from support.prompts import change_text, digest, write_prompt_bundle


def test_render_template_preserves_json_braces_and_single_pass_substitution():
    template = '输出 JSON：{"device": "{{device}}", "meta": {"tag": "{{tag}}"}}\n说明：{{note}}\n时间：{current_time}'
    rendered = render_template(template, {
        "device": "A08",
        "tag": "{{note}}",
        "note": "值 {{device}} 与 {literal}",
    })
    assert rendered == (
        '输出 JSON：{"device": "A08", "meta": {"tag": "{{note}}"}}\n'
        '说明：值 {{device}} 与 {literal}\n'
        '时间：{current_time}'
    )
    assert render_template('{"outer": {"inner": {{val}}}}', {"val": "1"}) == '{"outer": {"inner": 1}}'
    assert render_template('{"outer": {"inner": 1}}') == '{"outer": {"inner": 1}}'
    assert render_template("{{x}}-{{x}}", {"x": "{{x}}"}) == "{{x}}-{{x}}"


@pytest.mark.parametrize("bad_template", [
    "{{}}", "{{ key }}", "{{a.b}}", "{{a[0]}}", "{{a()}}", "{{1bad}}",
    "{{a+b}}", "{{unclosed", "{{{a}}}", "hello\x00{{a}}",
])
def test_invalid_placeholder_syntax_is_rejected(bad_template):
    with pytest.raises(ValueError):
        template_placeholders(bad_template)
    with pytest.raises(ValueError):
        render_template(bad_template, {"a": "1"})


def test_render_template_checks_missing_extra_and_types():
    with pytest.raises(ValueError, match="Missing.*target"):
        render_template("检查 {{device}} 与 {{target}}", {"device": "A08"})
    with pytest.raises(ValueError, match="Unexpected.*extra"):
        render_template("检查 {{device}}", {"device": "A08", "extra": "x"})
    with pytest.raises(ValueError, match="Unexpected.*extra"):
        render_template("无占位符正文", {"extra": "x"})
    for invalid in (123, True, None, ["a"], {"a": "b"}):
        with pytest.raises(TypeError, match="device"):
            render_template("检查 {{device}}", {"device": invalid})
    with pytest.raises(ValueError, match="NUL"):
        render_template("检查 {{device}}", {"device": "A08\x00bad"})
    with pytest.raises(TypeError):
        render_template(123, {})
    with pytest.raises(TypeError):
        render_template("ok", ["not-a-mapping"])


@pytest.mark.parametrize("bad_path", [
    "", "/", "/abs.md", "dir/", "a//b.md", ".", "..", "../secret.md",
    "sub/../../secret.md", "sub/./a.md", r"sub\a.md", "C:a.md", "a.md ",
    "a.md.", "CON", "sub/NUL", "a\x00.md",
])
def test_invalid_prompt_paths_are_rejected(bad_path):
    with pytest.raises(ValueError):
        validate_prompt_path(bad_path)


def test_business_prompts_declaration_validation_and_immutability():
    prompts = BusinessPrompts(
        bundle="manifest.yaml",
        requirements={"report": "requirements/report.md"},
        compression="compression.md",
    )
    assert prompts.bundle == "manifest.yaml"
    assert prompts.requirements["report"] == "requirements/report.md"
    assert prompts.compression == "compression.md"
    with pytest.raises(FrozenInstanceError):
        prompts.compression = None
    with pytest.raises(TypeError):
        prompts.requirements["other"] = "x.md"

    for invalid in ("", "../outside.yaml", "/abs.yaml", "a//b.yaml"):
        with pytest.raises(ValueError):
            BusinessPrompts(bundle=invalid)
    with pytest.raises(ValueError):
        BusinessPrompts(bundle="manifest.yaml", requirements={"": "r.md"})
    with pytest.raises(ValueError):
        BusinessPrompts(bundle="manifest.yaml", requirements={" bad ": "r.md"})
    with pytest.raises(ValueError):
        BusinessPrompts(bundle="manifest.yaml", requirements="bad")
    with pytest.raises(ValueError):
        BusinessPrompts(bundle="manifest.yaml", compression="/etc/passwd")
    with pytest.raises(ValueError):
        BusinessPrompts(bundle="manifest.yaml", public_instructions="yes")


def test_read_prompt_file_enforces_root_boundary_utf8_and_nul(tmp_path):
    root = tmp_path / "prompts"
    root.mkdir()
    outside = tmp_path / "outside.md"
    outside.write_text("secret", encoding="utf-8")

    (root / "ok.md").write_bytes("\ufeff中文提示词\n".encode("utf-8"))
    assert read_prompt_file(root, "ok.md") == "中文提示词\n"

    (root / "crlf.md").write_bytes("\ufeff第一行\r\n第二行\r第三行\r\n".encode("utf-8"))
    assert read_prompt_file(root, "crlf.md") == "第一行\n第二行\n第三行\n"
    assert "\r" not in read_prompt_file(root, "crlf.md")

    (root / "bad_utf8.md").write_bytes(b"\xff\xfeinvalid")
    with pytest.raises(ValueError, match="UTF-8"):
        read_prompt_file(root, "bad_utf8.md")

    (root / "has_nul_byte.md").write_bytes(b"hello\x00world")
    with pytest.raises(ValueError, match="NUL"):
        read_prompt_file(root, "has_nul_byte.md")

    (root / "folder").mkdir()
    with pytest.raises(ValueError, match="regular file"):
        read_prompt_file(root, "folder")

    with pytest.raises(ValueError, match="not found"):
        read_prompt_file(root, "missing.md")


def test_read_prompt_file_blocks_link_escape(monkeypatch, tmp_path):
    root = tmp_path / "prompts"
    root.mkdir()
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    outside_file = outside_dir / "secret.md"
    outside_file.write_text("secret", encoding="utf-8")

    link = root / "escape.md"
    try:
        link.symlink_to(outside_file)
    except OSError:
        real_resolve = Path.resolve

        def fake_resolve(self, strict=False):
            if self == link:
                return real_resolve(outside_file, strict=strict)
            return real_resolve(self, strict=strict)

        monkeypatch.setattr(Path, "resolve", fake_resolve)
    with pytest.raises(ValueError, match="escapes"):
        read_prompt_file(root, "escape.md")


def test_framework_assets_are_separated_and_legacy_files_removed():
    assert not (APP / "framework/agentscope/prompt.py").exists()
    assert not (APP / "framework/agentscope/common.md").exists()
    assert not (APP / "framework/agentscope/history_access.py").exists()
    assert not (APP / "framework/agentscope/context/prompts").exists()
    assert (APP / "framework/agentscope/context/prompt.py").is_file()
    assert (APP / "framework/agentscope/context/history_access.py").is_file()
    assert not (PROMPTS_ROOT / "system/common.md").exists()
    assert not (PROMPTS_ROOT / "system/agent.md").exists()
    assert not (BUSINESS_PROMPTS_ROOT / "agent.md").exists()
    for relative in ("platform/EXECUTION_CONTRACT.md", "agent/PROFILE.md", "agent/SOUL.md",
                     "agent/AGENTS.md", "runtime/TASK_CONTEXT.md"):
        assert (PROMPTS_ROOT / relative).is_file()
    for name in ("BUSINESS.md", "WORKFLOW.md", "OUTPUT.md", "manifest.yaml"):
        assert (BUSINESS_PROMPTS_ROOT / name).is_file()

    loaded = load_framework_templates()
    assert set(loaded.templates) == set(FRAMEWORK_TEMPLATE_SCHEMA)
    for rel in FRAMEWORK_TEMPLATE_SCHEMA:
        assert (PROMPTS_ROOT / rel).is_file()


def test_prompt_bundle_validates_and_renders_four_layers(tmp_path):
    path = write_prompt_bundle(tmp_path)
    manifest = yaml.safe_load(path.read_text(encoding="utf-8"))
    snapshot = validate_prompt_bundle(manifest, business_root=tmp_path, framework_root=PROMPTS_ROOT)
    context = PromptBuildContext(run_id="r1", variables={
        "current_date": "2026-12-30", "timezone": "Asia/Shanghai"})
    result = PromptManager().build(snapshot, context)
    assert [segment.priority for segment in result.segments] == [5, 10, 30, 90]
    assert result.text == "\n\n".join(segment.text for segment in result.segments)
    assert result.text.startswith("以下是平台固定规则")
    assert "当前日期为 2026-12-30" in result.text
    assert "当前时区为 Asia/Shanghai" in result.text
    assert result.token_count > 0
    assert snapshot.bundle_key == "test-bundle"
    assert snapshot.environment == "test"
    assert snapshot.release_seq == 1

    # Closing the optional task-context layer omits only that layer.
    closed = PromptManager().build(snapshot, PromptBuildContext(
        run_id="r2", variables=context.variables, task_context_enabled=False))
    assert [segment.priority for segment in closed.segments] == [5, 10, 30]
    assert "本次运行上下文" not in closed.text

    # Missing trusted variable fails strictly instead of guessing.
    with pytest.raises(PromptBundleError, match="Missing trusted task context variable"):
        PromptManager().build(snapshot, PromptBuildContext(run_id="r3", variables={}))


@pytest.mark.parametrize("case, message", [
    ("missing-file", "not found"),
    ("missing-business", "requires exactly 3"),
    ("traversal", "Invalid prompt path"),
    ("unknown-contributor", "Unknown prompt contributor"),
    ("disabled-required", "cannot be disabled"),
    ("digest", "digest mismatch"),
    ("duplicate", "duplicate prompt resource key"),
    ("wrong-priority", "wrong priority"),
    ("empty-required", "is empty"),
])
def test_prompt_bundle_rejects_invalid_candidates(tmp_path, case, message):
    write_prompt_bundle(tmp_path)
    manifest = yaml.safe_load((tmp_path / "manifest.yaml").read_text(encoding="utf-8"))
    if case == "missing-file":
        manifest["resources"][0]["file"] = "platform/MISSING.md"
    elif case == "missing-business":
        del manifest["resources"][5]
    elif case == "traversal":
        manifest["resources"][0]["file"] = "../outside.md"
    elif case == "unknown-contributor":
        manifest["resources"][0]["contributor"] = "UnknownContributor"
    elif case == "disabled-required":
        manifest["resources"][0]["enabled"] = False
    elif case == "digest":
        manifest["resources"][0]["digest"] = "sha256:" + "0" * 64
    elif case == "duplicate":
        manifest["resources"][1]["key"] = manifest["resources"][0]["key"]
    elif case == "wrong-priority":
        manifest["resources"][1]["priority"] = 30
    elif case == "empty-required":
        (tmp_path / "BUSINESS.md").write_text("  ", encoding="utf-8")
        manifest["resources"][4]["digest"] = digest("")
    with pytest.raises(ValueError, match=message):
        validate_prompt_bundle(manifest, business_root=tmp_path, framework_root=PROMPTS_ROOT)


def test_prompt_bundle_blocks_symlink_escape(tmp_path, monkeypatch):
    write_prompt_bundle(tmp_path)
    manifest = yaml.safe_load((tmp_path / "manifest.yaml").read_text(encoding="utf-8"))
    outside = tmp_path.parent / "outside-business.md"
    outside.write_text("secret", encoding="utf-8")
    link = tmp_path / "BUSINESS.md"
    link.unlink()
    try:
        link.symlink_to(outside)
    except OSError:
        real_resolve = Path.resolve

        def fake_resolve(self, strict=False):
            if self == link:
                return real_resolve(outside, strict=strict)
            return real_resolve(self, strict=strict)

        monkeypatch.setattr(Path, "resolve", fake_resolve)
    with pytest.raises(ValueError, match="escapes"):
        validate_prompt_bundle(manifest, business_root=tmp_path, framework_root=PROMPTS_ROOT)


def test_prompt_bundle_budget_limit_and_task_context_switch(tmp_path):
    write_prompt_bundle(tmp_path, budget={"warn_tokens": 1, "limit_tokens": 10})
    manifest = yaml.safe_load((tmp_path / "manifest.yaml").read_text(encoding="utf-8"))
    with pytest.raises(PromptBudgetExceeded):
        validate_prompt_bundle(manifest, business_root=tmp_path, framework_root=PROMPTS_ROOT)

    write_prompt_bundle(tmp_path, task_context_enabled=False)
    snapshot = validate_prompt_bundle(
        yaml.safe_load((tmp_path / "manifest.yaml").read_text(encoding="utf-8")),
        business_root=tmp_path, framework_root=PROMPTS_ROOT)
    result = PromptManager().build(snapshot, PromptBuildContext(
        run_id="r", variables={"current_date": "2026-12-30", "timezone": "Asia/Shanghai"}))
    assert [segment.priority for segment in result.segments] == [5, 10, 30]


def test_compile_prompts_validates_manifest_business_and_framework_assets(tmp_path):
    root = tmp_path / "business_prompts"
    write_prompt_bundle(root)
    (root / "req.md").write_text("分析对象：{{device}}", encoding="utf-8")
    (root / "comp.md").write_text("摘要时间 {current_time}", encoding="utf-8")

    app = BusinessApp(
        AgentData(name="assistant"),
        prompts=BusinessPrompts(bundle="manifest.yaml",
                                requirements={"inspect": "req.md"}, compression="comp.md"),
        branding=Branding(),
    )
    compiled = compile_business_prompts(app, business_root=root)
    assert compiled.snapshot.bundle_key == "test-bundle"
    assert compiled.render_requirement("inspect", {"device": "A08"}) == "分析对象：A08"
    assert compiled.compression == "摘要时间 {current_time}"
    assert compiled.custom_compression is True

    # A missing manifest is rejected.
    missing_app = replace(app, prompts=BusinessPrompts(bundle="missing.yaml"))
    with pytest.raises(ValueError, match="not found"):
        compile_business_prompts(missing_app, business_root=root)

    # A requirement template with placeholder syntax that cannot render is rejected.
    (root / "bad_req.md").write_text("错误 {{a.b}}", encoding="utf-8")
    with pytest.raises(ValueError, match="placeholder"):
        compile_business_prompts(replace(app, prompts=BusinessPrompts(
            bundle="manifest.yaml", requirements={"bad": "bad_req.md"})), business_root=root)

    # An empty requirement template is rejected.
    (root / "blank.md").write_text("   \n\t ", encoding="utf-8")
    with pytest.raises(ValueError, match="empty"):
        compile_business_prompts(replace(app, prompts=BusinessPrompts(
            bundle="manifest.yaml", requirements={"blank": "blank.md"})), business_root=root)

    # Compression prompts must be static and non-empty.
    (root / "bad_comp.md").write_text("不允许 {{var}} 和 {current_time}", encoding="utf-8")
    with pytest.raises(ValueError, match="placeholders"):
        compile_business_prompts(replace(app, prompts=BusinessPrompts(
            bundle="manifest.yaml", compression="bad_comp.md")), business_root=root)

    # Conflict with explicit AgentData.system_prompt (both model_fields_set and low-level override).
    conflict_sys = replace(app, agent=AgentData(name="assistant", system_prompt="explicit"))
    with pytest.raises(ValueError, match="conflicts with AgentData.system_prompt"):
        compile_business_prompts(conflict_sys, business_root=root)
    constructed_sys = AgentData.model_construct(name="assistant", system_prompt="low-level-override")
    with pytest.raises(ValueError, match="conflicts with AgentData.system_prompt"):
        compile_business_prompts(replace(app, agent=constructed_sys), business_root=root)

    # Conflict with explicit ContextConfig.compression_prompt.
    agent_comp = AgentData(name="assistant")
    agent_comp.chat_config.context_config = ContextConfig(compression_prompt="explicit {current_time}")
    with pytest.raises(ValueError, match="conflicts with ContextConfig.compression_prompt"):
        compile_business_prompts(replace(app, agent=agent_comp), business_root=root)

    # Legacy AgentData.system_prompt without BusinessPrompts still renders the same four layers.
    legacy = BusinessApp(AgentData(name="legacy", system_prompt="旧应用指令"), branding=Branding())
    compiled_legacy = compile_business_prompts(legacy, business_root=root)
    legacy_text = compiled_legacy.preview().text
    assert "旧应用指令" in legacy_text
    assert legacy_text.startswith("以下是平台固定规则")
    assert "本次运行上下文" in legacy_text
    assert compiled_legacy.custom_compression is False

    # Legacy mode still rejects blank system_prompt.
    with pytest.raises(ValueError, match="system_prompt"):
        compile_business_prompts(
            BusinessApp(AgentData(name="legacy", system_prompt="   "), branding=Branding()),
            business_root=root,
        )

    # Corrupted / missing framework template fails fast.
    broken_fw = tmp_path / "broken_fw"
    broken_fw.mkdir()
    with pytest.raises(ValueError, match="not found"):
        compile_business_prompts(app, business_root=root, templates_root=broken_fw)


def test_prompt_assets_respect_mount_protection_and_managed_upgrade():
    from scripts import template as template_cli

    selected = template_cli.mounts("agent", None)
    for rel in ("app/business/prompts/README.md", "app/business/prompts/BUSINESS.md",
                "app/business/prompts/WORKFLOW.md", "app/business/prompts/OUTPUT.md",
                "app/business/prompts/manifest.yaml"):
        assert not template_cli.managed(f"agent/{rel}", selected)
    for rel in FRAMEWORK_TEMPLATE_SCHEMA:
        assert template_cli.managed(f"agent/app/framework/prompts/{rel}", selected)
    for rel in ("platform/EXECUTION_CONTRACT.md", "agent/PROFILE.md", "agent/SOUL.md",
                "agent/AGENTS.md", "runtime/TASK_CONTEXT.md"):
        assert template_cli.managed(f"agent/app/framework/prompts/{rel}", selected)


def test_prompt_bundle_source_refresh_keeps_last_valid_candidate(tmp_path):
    from app.framework.prompts.loader import compile_prompts
    from app.framework.prompts.declarations import BusinessPrompts
    from app.framework.prompts.bundle import PromptBuildContext

    write_prompt_bundle(tmp_path, ("最初业务定义。", "最初办理流程。", "最初交付规范。"))
    compiled = compile_prompts(BusinessPrompts(bundle="manifest.yaml"), fallback_instructions="",
                               business_root=tmp_path)
    source = compiled.source
    original = source.snapshot
    (tmp_path / "BUSINESS.md").write_text("摘要未更新的业务定义。", encoding="utf-8")
    assert source.refresh() is original
    assert source.last_error is not None
    change_text(tmp_path, "BUSINESS.md", "更新后的业务定义。")
    refreshed = source.refresh()
    assert refreshed is not original
    assert source.last_error is None
    context = PromptBuildContext(run_id="r", variables={
        "current_date": "2026-12-30", "timezone": "Asia/Shanghai"})
    result = PromptManager().build(refreshed, context)
    assert "更新后的业务定义。" in result.text


def test_trusted_task_context_variables_cross_midnight_in_configured_timezone():
    from datetime import UTC, datetime

    from app.framework.prompts.task_context import trusted_task_context_variables

    values = trusted_task_context_variables(
        datetime(2026, 12, 30, 23, 30, tzinfo=UTC), timezone="Asia/Shanghai")
    assert values == {"current_date": "2026-12-31", "timezone": "Asia/Shanghai"}
    with pytest.raises(ValueError, match="Unknown task context time zone"):
        trusted_task_context_variables(timezone="Not/AZone")