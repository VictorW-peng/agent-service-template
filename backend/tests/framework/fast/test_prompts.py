"""Fast rule tests for prompt template rendering, path safety, and compilation."""
from dataclasses import FrozenInstanceError, replace
from pathlib import Path

import pytest
from agentscope.agent import ContextConfig
from agentscope.app.storage import AgentData

from app.extensions import Branding, BusinessApp, BusinessPrompts
from app.framework.agentscope.context.prompt import compile_business_prompts
from app.framework.config.paths import APP, BUSINESS_PROMPTS_ROOT
from app.framework.prompts.loader import (
    FRAMEWORK_TEMPLATE_SCHEMA,
    PROMPTS_ROOT,
    load_framework_templates,
)
from app.framework.prompts.template import (
    read_prompt_file,
    render_template,
    template_placeholders,
    validate_prompt_path,
)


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
    "{{}}",
    "{{ key }}",
    "{{a.b}}",
    "{{a[0]}}",
    "{{a()}}",
    "{{1bad}}",
    "{{a+b}}",
    "{{unclosed",
    "{{{a}}}",
    "hello\x00{{a}}",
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
    "",
    "/",
    "/abs.md",
    "dir/",
    "a//b.md",
    ".",
    "..",
    "../secret.md",
    "sub/../../secret.md",
    "sub/./a.md",
    r"sub\a.md",
    "C:a.md",
    "a.md ",
    "a.md.",
    "CON",
    "sub/NUL",
    "a\x00.md",
])
def test_invalid_prompt_paths_are_rejected(bad_path):
    with pytest.raises(ValueError):
        validate_prompt_path(bad_path)


def test_business_prompts_declaration_validation_and_immutability():
    prompts = BusinessPrompts(
        instructions=("base.md", "domain/rules.md"),
        requirements={"report": "requirements/report.md"},
        compression="compression.md",
    )
    assert prompts.instructions == ("base.md", "domain/rules.md")
    assert prompts.requirements["report"] == "requirements/report.md"
    assert prompts.compression == "compression.md"
    with pytest.raises(FrozenInstanceError):
        prompts.compression = None
    with pytest.raises(TypeError):
        prompts.requirements["other"] = "x.md"

    with pytest.raises(ValueError):
        BusinessPrompts(instructions=())
    with pytest.raises(ValueError):
        BusinessPrompts(instructions=["agent.md"])
    with pytest.raises(ValueError):
        BusinessPrompts(instructions=("agent.md", "agent.md"))
    with pytest.raises(ValueError):
        BusinessPrompts(instructions=("../outside.md",))
    with pytest.raises(ValueError):
        BusinessPrompts(instructions=("agent.md",), requirements={"": "r.md"})
    with pytest.raises(ValueError):
        BusinessPrompts(instructions=("agent.md",), requirements={" bad ": "r.md"})
    with pytest.raises(ValueError):
        BusinessPrompts(instructions=("agent.md",), requirements="bad")
    with pytest.raises(ValueError):
        BusinessPrompts(instructions=("agent.md",), compression="/etc/passwd")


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
        # Sandboxed Windows environments disallow symlink/junction creation; simulate resolved escape.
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
    assert not (BUSINESS_PROMPTS_ROOT / "system.md").exists()
    assert (BUSINESS_PROMPTS_ROOT / "README.md").is_file()
    assert (BUSINESS_PROMPTS_ROOT / "agent.md").is_file()

    loaded = load_framework_templates()
    assert set(loaded.templates) == set(FRAMEWORK_TEMPLATE_SCHEMA)
    for rel in FRAMEWORK_TEMPLATE_SCHEMA:
        assert (PROMPTS_ROOT / rel).is_file()


def test_compile_prompts_validates_business_and_framework_assets(tmp_path):
    root = tmp_path / "business_prompts"
    root.mkdir()
    (root / "base.md").write_text("角色基础指令", encoding="utf-8")
    (root / "domain.md").write_text("领域规则与 JSON 示例 {\"k\": 1}", encoding="utf-8")
    (root / "req.md").write_text("分析对象：{{device}}", encoding="utf-8")
    (root / "comp.md").write_text("摘要时间 {current_time}", encoding="utf-8")

    app = BusinessApp(
        AgentData(name="assistant"),
        prompts=BusinessPrompts(
            instructions=("base.md", "domain.md"),
            requirements={"inspect": "req.md"},
            compression="comp.md",
        ),
        branding=Branding(),
    )
    compiled = compile_business_prompts(app, business_root=root)
    assert compiled.instructions == "角色基础指令\n\n领域规则与 JSON 示例 {\"k\": 1}"
    assert compiled.render_requirement("inspect", {"device": "A08"}) == "分析对象：A08"
    assert compiled.compression == "摘要时间 {current_time}"
    assert compiled.custom_compression is True

    # Blank instructions
    (root / "blank.md").write_text("   \n\t ", encoding="utf-8")
    with pytest.raises(ValueError, match="blank"):
        compile_business_prompts(replace(app, prompts=BusinessPrompts(instructions=("blank.md",))), business_root=root)

    # Static instruction with placeholder
    (root / "bad_static.md").write_text("不允许 {{var}}", encoding="utf-8")
    with pytest.raises(ValueError, match="placeholders"):
        compile_business_prompts(replace(app, prompts=BusinessPrompts(instructions=("bad_static.md",))), business_root=root)

    # Compression with double-brace placeholder
    (root / "bad_comp.md").write_text("不允许 {{var}} 和 {current_time}", encoding="utf-8")
    with pytest.raises(ValueError, match="placeholders"):
        compile_business_prompts(
            replace(app, prompts=BusinessPrompts(instructions=("base.md",), compression="bad_comp.md")),
            business_root=root,
        )

    # Empty requirement template or bad syntax
    (root / "bad_req.md").write_text("错误 {{a.b}}", encoding="utf-8")
    with pytest.raises(ValueError, match="placeholder"):
        compile_business_prompts(
            replace(app, prompts=BusinessPrompts(instructions=("base.md",), requirements={"bad": "bad_req.md"})),
            business_root=root,
        )
    with pytest.raises(ValueError, match="empty"):
        compile_business_prompts(
            replace(app, prompts=BusinessPrompts(instructions=("base.md",), requirements={"blank": "blank.md"})),
            business_root=root,
        )

    # Conflict with explicit AgentData.system_prompt (both model_fields_set and low-level override)
    conflict_sys = replace(app, agent=AgentData(name="assistant", system_prompt="explicit"))
    with pytest.raises(ValueError, match="conflicts with AgentData.system_prompt"):
        compile_business_prompts(conflict_sys, business_root=root)
    constructed_sys = AgentData.model_construct(name="assistant", system_prompt="low-level-override")
    with pytest.raises(ValueError, match="conflicts with AgentData.system_prompt"):
        compile_business_prompts(replace(app, agent=constructed_sys), business_root=root)

    # CRLF multi-line business prompts normalize to LF in instructions, requirements, and compression
    (root / "crlf_agent.md").write_bytes("行一\r\n行二\r\n".encode("utf-8"))
    (root / "crlf_req.md").write_bytes("目标：{{device}}\r\n要求：核对\r\n".encode("utf-8"))
    (root / "crlf_comp.md").write_bytes("压缩规则\r\n时间={current_time}\r\n".encode("utf-8"))
    compiled_crlf = compile_business_prompts(
        replace(app, prompts=BusinessPrompts(
            instructions=("crlf_agent.md",),
            requirements={"r": "crlf_req.md"},
            compression="crlf_comp.md",
        )),
        business_root=root,
    )
    assert compiled_crlf.instructions == "行一\n行二"
    assert compiled_crlf.render_requirement("r", {"device": "A08"}) == "目标：A08\n要求：核对"
    assert compiled_crlf.compression == "压缩规则\n时间={current_time}"

    # Conflict with explicit ContextConfig.compression_prompt
    agent_comp = AgentData(name="assistant")
    agent_comp.chat_config.context_config = ContextConfig(compression_prompt="explicit {current_time}")
    with pytest.raises(ValueError, match="conflicts with ContextConfig.compression_prompt"):
        compile_business_prompts(replace(app, agent=agent_comp), business_root=root)

    # Compatible legacy mode when prompts is omitted
    legacy = BusinessApp(AgentData(name="legacy", system_prompt="旧应用指令"), branding=Branding())
    compiled_legacy = compile_business_prompts(legacy, business_root=root)
    assert compiled_legacy.instructions == "旧应用指令"
    assert compiled_legacy.custom_compression is False

    # Legacy mode still rejects blank system_prompt
    with pytest.raises(ValueError, match="system_prompt"):
        compile_business_prompts(BusinessApp(AgentData(name="legacy", system_prompt="   "), branding=Branding()), business_root=root)

    # Corrupted / missing framework template fails fast
    broken_fw = tmp_path / "broken_fw"
    broken_fw.mkdir()
    with pytest.raises(ValueError, match="not found"):
        compile_business_prompts(app, business_root=root, templates_root=broken_fw)


def test_prompt_assets_respect_mount_protection_and_managed_upgrade():
    from scripts import template as template_cli

    selected = template_cli.mounts("agent", None)
    for rel in ("app/business/prompts/README.md", "app/business/prompts/agent.md"):
        assert not template_cli.managed(f"agent/{rel}", selected)
    for rel in FRAMEWORK_TEMPLATE_SCHEMA:
        path = f"agent/app/framework/prompts/{rel}"
        assert template_cli.managed(path, selected)
