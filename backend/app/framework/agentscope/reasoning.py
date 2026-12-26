"""The default gateway formatter never sends private thinking blocks."""


def without_thinking(message):
    if not any(block.type == "thinking" for block in message.content):
        return message
    return message.model_copy(update={"content": [b for b in message.content if b.type != "thinking"]})


def protocol_messages(messages):
    return [without_thinking(message) for message in messages]
