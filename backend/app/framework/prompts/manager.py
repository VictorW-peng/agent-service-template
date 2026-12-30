"""Four prompt contributors and the deterministic base prompt assembly."""
from __future__ import annotations

from typing import Protocol

from .bundle import (
    CONTRIBUTOR_PRIORITIES,
    TRUSTED_TASK_CONTEXT_VARIABLES,
    PromptBudgetExceeded,
    PromptBuildContext,
    PromptBuildResult,
    PromptBundleError,
    PromptBundleSnapshot,
    PromptResource,
    PromptSegment,
    estimate_tokens,
)
from .template import render_template, template_placeholders


class PromptContributor(Protocol):
    """Builds one priority layer from an immutable snapshot and run context."""

    name: str
    priority: int

    def build(self, snapshot: PromptBundleSnapshot, context: PromptBuildContext) -> PromptSegment | None: ...


def _static_placeholder_guard(entry: PromptResource) -> None:
    if entry.contributor == "TaskContextContributor":
        return
    placeholders = template_placeholders(entry.text)
    if placeholders:
        raise PromptBundleError(
            f"Static prompt resource must not contain placeholders: {entry.resource_key}"
        )


class _JoinedContributor:
    name = ""
    priority = 0

    def build(self, snapshot: PromptBundleSnapshot, context: PromptBuildContext) -> PromptSegment | None:
        entries = [r for r in snapshot.resources if r.contributor == self.name and r.enabled]
        texts: list[str] = []
        keys: list[str] = []
        for entry in entries:
            text = entry.text.strip()
            if not text:
                if entry.required:
                    raise PromptBundleError(f"Required prompt resource is empty: {entry.resource_key}")
                continue
            texts.append(text)
            keys.append(entry.resource_key)
        if not texts:
            return None
        text = "\n\n".join(texts)
        return PromptSegment(priority=self.priority, contributor=self.name, text=text,
                             resource_keys=tuple(keys), token_count=estimate_tokens(text))


class ProtectedExecutionContractContributor(_JoinedContributor):
    name = "ProtectedExecutionContractContributor"
    priority = CONTRIBUTOR_PRIORITIES[name]


class AgentPromptContributor(_JoinedContributor):
    name = "AgentPromptContributor"
    priority = CONTRIBUTOR_PRIORITIES[name]


class BusinessPromptContributor(_JoinedContributor):
    name = "BusinessPromptContributor"
    priority = CONTRIBUTOR_PRIORITIES[name]


class TaskContextContributor:
    name = "TaskContextContributor"
    priority = CONTRIBUTOR_PRIORITIES[name]

    def build(self, snapshot: PromptBundleSnapshot, context: PromptBuildContext) -> PromptSegment | None:
        if not context.task_context_enabled:
            return None
        entries = [r for r in snapshot.resources if r.contributor == self.name and r.enabled]
        if not entries:
            return None
        entry = entries[0]
        placeholders = template_placeholders(entry.text)
        unknown = placeholders - TRUSTED_TASK_CONTEXT_VARIABLES
        if unknown:
            raise PromptBundleError(
                "Task context references an unregistered variable: " + ", ".join(sorted(unknown))
            )
        missing = placeholders - context.variables.keys()
        if missing:
            raise PromptBundleError(
                "Missing trusted task context variable: " + ", ".join(sorted(missing))
            )
        params = {key: context.variables[key] for key in placeholders}
        try:
            text = render_template(entry.text, params).strip()
        except (TypeError, ValueError) as exc:
            raise PromptBundleError(f"Task context rendering failed: {exc}") from exc
        if not text:
            return None
        return PromptSegment(priority=self.priority, contributor=self.name, text=text,
                             resource_keys=(entry.resource_key,), token_count=estimate_tokens(text))


def default_contributors() -> tuple[PromptContributor, ...]:
    return (
        ProtectedExecutionContractContributor(),
        AgentPromptContributor(),
        BusinessPromptContributor(),
        TaskContextContributor(),
    )


class PromptManager:
    """Assemble the single base system prompt from the four fixed layers."""

    def __init__(self, contributors=None):
        self.contributors = tuple(sorted(
            default_contributors() if contributors is None else contributors,
            key=lambda contributor: contributor.priority,
        ))
        priorities = [contributor.priority for contributor in self.contributors]
        if len(set(priorities)) != len(priorities):
            raise PromptBundleError("Prompt contributors must have distinct priorities")

    def build(self, snapshot: PromptBundleSnapshot, context: PromptBuildContext) -> PromptBuildResult:
        segments: list[PromptSegment] = []
        for contributor in self.contributors:
            segment = contributor.build(snapshot, context)
            if segment is None:
                continue
            text = segment.text.strip()
            if not text:
                continue
            if text != segment.text:
                segment = PromptSegment(
                    priority=segment.priority, contributor=segment.contributor, text=text,
                    resource_keys=segment.resource_keys, token_count=estimate_tokens(text),
                )
            segments.append(segment)
        text = "\n\n".join(segment.text for segment in segments)
        token_count = estimate_tokens(text)
        if snapshot.budget_limit_tokens is not None and token_count > snapshot.budget_limit_tokens:
            raise PromptBudgetExceeded(
                f"Prompt bundle exceeds its token limit: {token_count} > {snapshot.budget_limit_tokens}"
            )
        warn_exceeded = (snapshot.budget_warn_tokens is not None
                         and token_count > snapshot.budget_warn_tokens)
        return PromptBuildResult(text=text, segments=tuple(segments), token_count=token_count,
                                 warn_exceeded=warn_exceeded)


def validate_static_placeholders(snapshot: PromptBundleSnapshot) -> None:
    for entry in snapshot.resources:
        if entry.enabled:
            _static_placeholder_guard(entry)

