"""Project committed SDK blocks and incremental events into one public run."""

from collections import defaultdict
from itertools import chain


def tool_identity(start):
    return {field: start[field] for field in ("name", "source", "invocation_id", "initiator") if start.get(field) is not None}


def tool_key(data):
    return data.get("invocation_id") or (data.get("reply_id"), data["tool_call_id"])


def project(run, events, final_blocks):
    texts = {}
    tools = {}
    started = {}
    models = defaultdict(set)
    replies_by_call = defaultdict(set)
    for data in chain((event.payload for event in events), final_blocks):
        if data.get("tool_call_id") is not None and data.get("reply_id") is not None:
            replies_by_call[data["tool_call_id"]].add(data["reply_id"])
    for event in events:
        kind, data = event.event_type, event.payload
        key = (data.get("reply_id"), data.get("block_index", 0))
        if kind == "answer.delta":
            texts[key] = texts.get(key, "") + data["text"]
        elif kind.startswith("tool."):
            call = data["tool_call_id"]
            reply = data.get("reply_id")
            if not data.get("invocation_id") and reply is None and run["status"] in ("completed", "failed", "stopped", "interrupted"):
                # Older events may have only the call ID. Keep ambiguous output separate.
                candidates = replies_by_call[call] or run["reply_ids"]
                if len(candidates) == 1:
                    reply, = candidates
            key = data.get("invocation_id") or (reply, call)
            if data.get("initiator") == "model":
                models[reply, call].add(key)
            tool = tools.setdefault(key, {"reply_id": reply, "tool_call_id": call, "status": "running"})
            if kind == "tool.started":
                started[key] = tool_identity(data)
            for field in ("name", "source", "block_index"):
                if data.get(field) is not None:
                    tool[field] = data[field]
            if kind == "tool.output":
                output = data.get("output")
                if isinstance(output, str) and isinstance(tool.get("output", ""), str):
                    output = tool.get("output", "") + output
                tool["output"] = output
            if kind == "tool.finished":
                tool["status"] = data.get("status", "succeeded")
                if "output" in data:
                    tool["output"] = data["output"]
    for block in final_blocks:
        if block["type"] == "text":
            texts[(block["reply_id"], block["block_index"])] = block["text"]
        elif block["type"] == "tool":
            call = block["tool_call_id"]
            pair = (block["reply_id"], call)
            # SDK snapshots can collapse reused IDs. Keep each streamed result in that case.
            if len(models[pair]) > 1:
                continue
            tool = tools.setdefault(next(iter(models[pair]), pair), {"tool_call_id": call})
            tool.update({key: value for key, value in block.items() if key != "type" and value is not None})
    # Old adapters could attach another reply's tool name/source to deltas and finishes.
    for key, identity in started.items():
        tools[key].update(identity)
    if run["status"] in ("completed", "failed", "stopped", "interrupted"):
        for tool in tools.values():
            if tool.get("status") == "running":
                tool["status"] = "unknown"
    order = {reply: index for index, reply in enumerate(run["reply_ids"])}
    run["answer"] = "".join(texts[key] for key in sorted(texts, key=lambda k: (order.get(k[0], -1), k[1])))
    run["tools"] = list(tools.values())
