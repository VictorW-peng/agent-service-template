"""Project committed SDK blocks and incremental events into one public run."""

from collections import defaultdict
from itertools import chain

from .contracts import TERMINAL, thinking_identity


def public_description(data):
    # Legacy trial records were raw SDK deltas. Keep their cursor but never their value.
    return data["text"] if data.get("_public_source") == "native-v1" and isinstance(data.get("text"), str) else ""


def public_progress(data):
    if data.get("_progress_source") == "milestone-v1":
        return data.get("progress_text")


def tool_identity(start):
    return {field: start[field] for field in ("name", "source", "invocation_id", "initiator") if start.get(field) is not None}


def tool_key(data):
    return data.get("invocation_id") or (data.get("reply_id"), data["tool_call_id"])


def _acceptance_mode(events):
    """Classify how SDK tool blocks may merge without rewriting old runs."""
    accepted = [event.payload for event in events if event.event_type == "run.accepted"]
    if len(accepted) != 1:
        return None
    if "require_tool_start" not in accepted[0]:
        return "legacy"
    return "guarded" if accepted[0]["require_tool_start"] is True else None


def project(run, events, final_blocks):
    # SDK persistence is independent of the reviewed event stream. A snapshot
    # must not replace a protected answer or tool result with unpublished data.
    if any(event.payload.get("restricted_delivery") for event in events):
        final_blocks = ()
        run["requires_reuse"] = any(event.payload.get("requires_reuse") for event in events)
    texts = {}
    thinkings = {}
    confirmation_order = {}
    tools = {}
    started = {}
    started_payload = {}
    started_pairs = defaultdict(list)
    models = defaultdict(set)
    replies_by_call = defaultdict(set)
    mode = _acceptance_mode(events)
    for data in chain((event.payload for event in events), final_blocks):
        if data.get("tool_call_id") is not None and data.get("reply_id") is not None:
            replies_by_call[data["tool_call_id"]].add(data["reply_id"])
    for event in events:
        kind, data = event.event_type, event.payload
        key = (data.get("reply_id"), data.get("block_index", 0))
        if kind == "answer.delta":
            texts[key] = texts.get(key, "") + data["text"]
        elif kind.startswith("thinking."):
            if not thinking_identity(data):
                continue
            reply, index = key
            if kind == "thinking.started":
                thinkings.setdefault(key, dict(reply_id=reply, block_index=index, start_seq=event.seq,
                                               status="active", text="",
                                               **({"kind": "outline"} if data.get("kind") == "outline" else {})))
            elif (item := thinkings.get(key)) and item["status"] == "active":
                if kind == "thinking.delta":
                    item["text"] += public_description(data)
                elif kind == "thinking.finished":
                    item["status"] = "finished"
                    duration = data.get("duration_ms")
                    if item.get("kind") != "outline" and type(duration) is int and duration > 0:
                        item["duration_ms"] = duration
        elif kind in ("confirmation.requested", "confirmation.resolved"):
            confirmation_order.setdefault(data["confirmation"]["confirmation_id"], event.seq)
        elif kind.startswith("tool."):
            call = data["tool_call_id"]
            reply = data.get("reply_id")
            if not data.get("invocation_id") and reply is None and run["status"] in TERMINAL:
                # Older events may have only the call ID. Keep ambiguous output separate.
                candidates = replies_by_call[call] or run["reply_ids"]
                if len(candidates) == 1:
                    reply, = candidates
            key = data.get("invocation_id") or (reply, call)
            if data.get("initiator") == "model":
                models[reply, call].add(key)
            tool = tools.setdefault(key, {"reply_id": reply, "tool_call_id": call, "status": "running"})
            if hasattr(event, "seq"):
                tool.setdefault("start_seq", event.seq)
            if kind == "tool.started":
                started[key] = tool_identity(data)
                started_payload[key] = data
                started_pairs[reply, call].append(key)
            for field in ("name", "source", "block_index"):
                if data.get(field) is not None:
                    tool[field] = data[field]
            if kind == "tool.output" and "progress_text" in data:
                if key in started and tool["status"] == "running" and (progress := public_progress(data)):
                    tool.setdefault("progress", []).append(dict(seq=event.seq, text=progress))
                continue
            if kind == "tool.output":
                output = data.get("output")
                if isinstance(output, str) and isinstance(tool.get("output", ""), str):
                    output = tool.get("output", "") + output
                tool["output"] = output
            if kind == "tool.finished":
                if data.get("result_source") == "public_event":
                    # A model-only outcome revokes the start's SDK merge permission.
                    started_payload.pop(key, None)
                tool["status"] = data.get("status", "succeeded")
                if "output" in data:
                    tool["output"] = data["output"]
                if "output_status" in data:
                    tool["output_status"] = data["output_status"]
    for block in final_blocks:
        if block["type"] == "text":
            texts[(block["reply_id"], block["block_index"])] = block["text"]
        elif block["type"] == "tool":
            call = block["tool_call_id"]
            pair = (block["reply_id"], call)
            if mode == "legacy":
                # SDK snapshots can collapse reused IDs. Keep each streamed result in that case.
                if len(models[pair]) > 1:
                    continue
                tool = tools.setdefault(next(iter(models[pair]), pair), {"tool_call_id": call})
            elif mode == "guarded":
                # New runs accept SDK tool blocks only through one trusted, explicitly
                # mergeable start record for the same reply and call ID.
                keys = models.get(pair, set())
                if len(keys) != 1 or len(started_pairs.get(pair, ())) != 1:
                    continue
                key = next(iter(keys))
                start = started_payload.get(key)
                if (key not in tools or start is None
                        or start.get("reply_id") != block["reply_id"]
                        or start.get("tool_call_id") != call
                        or start.get("initiator") != "model"
                        or start.get("result_source") != "sdk"):
                    continue
                tool = tools[key]
            else:
                continue
            tool.update({field: value for field, value in block.items() if field != "type" and value is not None})
    # Old adapters could attach another reply's tool name/source to deltas and finishes.
    for key, identity in started.items():
        tools[key].update(identity)
    if run["status"] in TERMINAL:
        for tool in tools.values():
            if tool.get("status") == "running":
                tool["status"] = "unknown"
    order = {reply: index for index, reply in enumerate(run["reply_ids"])}
    run["thinking"] = sorted(thinkings.values(), key=lambda item: item["start_seq"])
    segments = run.pop("_segments", {})
    for item in run["thinking"]:
        item.update(segments.get(item["start_seq"], {"body_status": "status_only"}))
        if item["status"] == "active" and run["status"] in TERMINAL:
            item["status"] = "interrupted"
    for item in [run.get("pending_confirmation"), *run.get("confirmations", [])]:
        if item and item["confirmation_id"] in confirmation_order:
            item["start_seq"] = confirmation_order[item["confirmation_id"]]
    delivery = run.pop("knowledge_delivery", None)
    if delivery is not None:
        run["answer"] = delivery["answer"]
        run["citations"] = delivery["citations"]
    else:
        run["answer"] = "".join(texts[key] for key in sorted(texts, key=lambda k: (order.get(k[0], -1), k[1])))
        run["citations"] = []
    run["tools"] = list(tools.values())
