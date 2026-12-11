"""Project committed SDK blocks and incremental events into one public run."""


def project(run, events, final_blocks):
    texts = {}
    tools = {}
    for event in events:
        kind, data = event.event_type, event.payload
        key = (data.get("reply_id"), data.get("block_index", 0))
        if kind == "answer.delta":
            texts[key] = texts.get(key, "") + data["text"]
        elif kind.startswith("tool."):
            call = data["tool_call_id"]
            tool = tools.setdefault(call, {"tool_call_id": call, "status": "running"})
            for field in ("name", "source", "reply_id", "block_index"):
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
            tool = tools.setdefault(call, {"tool_call_id": call})
            tool.update({key: value for key, value in block.items() if key != "type" and value is not None})
    if run["status"] in ("completed", "failed", "stopped", "interrupted"):
        for tool in tools.values():
            if tool.get("status") == "running":
                tool["status"] = "unknown"
    order = {reply: index for index, reply in enumerate(run["reply_ids"])}
    run["answer"] = "".join(texts[key] for key in sorted(texts, key=lambda k: (order.get(k[0], -1), k[1])))
    run["tools"] = list(tools.values())
