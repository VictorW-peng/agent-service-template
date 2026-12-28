"""Single-recipient, non-replayable stream. No text passes through the event store."""
from collections import deque

PENDING_BYTES = 64 * 1024
PENDING_FRAMES = 128
BLOCK_BYTES = 256 * 1024
RUN_BYTES = 1024 * 1024


class PreviewFrame:
    def __init__(self, channel, block, number, text, truncated):
        self.channel = channel
        self.block = block
        self.number = number
        self.text = text
        self.truncated = truncated

    def take(self, sub):
        channel = self.channel
        if channel.sub is not sub or sub.ending or sub.active != channel.rid:
            return None
        channel.frames.discard(self)
        channel.pending -= len(self.text.encode())
        row = dict(type="thinking.preview", session_id=sub.sid, run_id=channel.rid,
                   reply_id=self.block[0], block_index=self.block[1], n=self.number,
                   text=self.text, restricted_delivery=True)
        if self.truncated:
            row["truncated"] = True
        if channel.completed and not channel.frames:
            channel.detach()
        return row


class LocalPreview:
    def __init__(self, page, rid, login):
        self.completed = False
        self.page = page
        self.rid = rid
        self.login = login
        self.sub = None
        self.block = None
        self.started = False
        self.total = self.pending = 0
        self.frames = set()
        self.waiting = deque()

    @property
    def bound(self):
        return self.sub is not None

    def finish(self, status):
        self.completed = status == "completed"
        if not self.completed or not self.frames:
            self.detach()

    def bind(self, sub):
        if (self.page and sub.page == self.page and not sub.ending
                and self.login.same_login(sub.access)):
            self.sub = sub
            self.page = None  # A disconnect must never make this run bindable again.
            sub.channels.add(self)

    def detach(self):
        if self.sub:
            self.sub.channels.discard(self)
        self.page = self.sub = None
        for frame in self.frames:
            frame.text = ""
        self.frames.clear()
        self.pending = 0
        self.waiting.clear()

    def flush(self):
        if self.started and self.sub and self.sub.online_ready:
            while self.waiting:
                self.sub.enqueue(self.waiting.popleft())

    def committed(self, row):
        if (row["reply_id"], row["block_index"]) == self.block:
            self.started = True
            self.flush()

    def finish_block(self, block):
        if block == self.block:
            self.flush()
            while self.waiting:
                frame = self.waiting.popleft()
                self.frames.discard(frame)
                self.pending -= len(frame.text.encode())
            self.block = None
            self.started = False

    def push(self, reply, index, text):
        if not self.page and not self.sub:
            return
        block = reply, index
        if self.block != block:
            self.block = block
            self.number = self.size = 0
            self.truncated = False
        if self.truncated:
            return
        # Reserve one frame for the truncation notice. No timer or socket wait
        # on the model path. Each fragment is immediately eligible for delivery.
        while text:
            if len(self.frames) >= PENDING_FRAMES:
                return
            remaining = min(RUN_BYTES - self.total, BLOCK_BYTES - self.size, PENDING_BYTES - self.pending)
            limit = min(4096, remaining)
            sample = text[:4096].encode()
            part = sample[:limit].decode(errors="ignore")
            size = len(part.encode())
            self.truncated = (len(self.frames) == PENDING_FRAMES - 1
                              or (remaining <= 4096 and len(text) > len(part)))
            self.number += 1
            self.pending += size
            self.size += size
            self.total += size
            frame = PreviewFrame(self, block, self.number, part, self.truncated)
            self.frames.add(frame)
            self.waiting.append(frame)
            self.flush()
            if self.truncated:
                break
            text = text[len(part):]
