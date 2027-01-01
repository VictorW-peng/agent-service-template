"""Bounded native reasoning storage, separate from the permanent event log."""
import asyncio
import logging
import os
import re
import time
from hashlib import sha256

import sqlalchemy as sa

from .schema import events, runs, sessions, thinking_segments as segments, thinking_parts as parts
from ..runtime.errors import Missing, StorageError

REFERENCE = "thinking.part.v1"
DENIED = {"access_revoked", "access_unavailable", "access_denied"}


def retention_days():
    value = os.getenv("THINKING_RETENTION_DAYS", "30")
    if len(value) > 7 or not value.isascii() or not value.isdecimal() or not 0 < int(value) <= 2900000:
        raise ValueError("THINKING_RETENTION_DAYS must be a positive, representable day count")
    return int(value)


def now_ms():
    return time.time_ns() // 1_000_000


def valid_request(proof):
    return isinstance(proof, str) and re.fullmatch(r"v1:[0-9a-f]{64}", proof) is not None


def bind(proof, policy, sid, rid, reply, index):
    # Keep the outbound fingerprint separate from the binding to this owner-scoped segment.
    return proof + ":" + sha256(repr((policy, sid, rid, reply, index, proof)).encode()).hexdigest()


def status(segment, policy):
    if segment is None or segment.error_code in DENIED:
        return {"body_status": "status_only"}
    remaining = segment.expires_at - now_ms()
    if remaining <= 0:
        return {"body_status": "expired"}
    request = (segment.proof or "")[:67]
    if not policy or not valid_request(request) or segment.proof != bind(
            request, policy, segment.session_id, segment.run_id, segment.reply_id, segment.block_index):
        return {"body_status": "status_only"}
    return dict(body_status="available", expires_at=segment.expires_at, remaining_ms=remaining)


def select_segments():
    return sa.select(segments, runs.c.run_no, runs.c.error_code).join_from(
        segments, runs, sa.and_(segments.c.run_id == runs.c.id, segments.c.session_id == runs.c.session_id,
                               segments.c.created_by == runs.c.created_by))


async def project_segments(conn, session_id, views, policy, run_id=None):
    query = select_segments().where(segments.c.session_id == session_id)
    if run_id is not None:
        query = query.where(segments.c.run_id == run_id)
    for segment in await conn.execute(query):
        info = status(segment, policy)
        if info["body_status"] == "available":
            info["through"] = segment.through
        views[segment.run_no].setdefault("_segments", {})[segment.start_seq] = info


async def append(store, conn, session, run, data, boot_id, source, duplicate):
    sid, rid = session["id"], run["id"]
    key = dict(reply_id=data["reply_id"], block_index=data["block_index"])
    n, text, proof = data["n"], data["text"], data["proof"]
    proof = bind(proof, store.thinking_policy, sid, rid, key["reply_id"], key["block_index"])
    target = sa.and_(segments.c.run_id == rid, segments.c.session_id == sid,
                     segments.c.reply_id == key["reply_id"], segments.c.block_index == key["block_index"])
    segment = (await conn.execute(sa.select(segments).where(target))).one_or_none()
    if segment and segment.expires_at <= now_ms():
        return 0
    if duplicate:
        if (not segment or duplicate.run_id != rid or duplicate.event_type != REFERENCE
                or segment.proof != proof or not await conn.scalar(sa.select(parts.c.id).where(
                    parts.c.segment_id == segment.id, parts.c.seq == duplicate.seq,
                    parts.c.n == n, parts.c.text == text))):
            raise StorageError("Conflicting native source")
        return duplicate.seq
    if run["status"] != 2:
        return None
    size = len(text.encode())
    if n == 1 and segment is None:
        start = await store._event(conn, session, rid, "thinking.started", key)
        session = dict(session, revision=start)
        result = await conn.execute(segments.insert().values(
            **store._audit, **key, session_id=sid, run_id=rid, start_seq=start, through=1, byte_count=size,
            proof=proof, expires_at=now_ms() + retention_days() * 86400000))
        segment_id = result.inserted_primary_key[0]
    else:
        if not segment or segment.end_seq or segment.through + 1 != n:
            raise StorageError("Non-contiguous native batch")
        if segment.proof != proof:
            raise StorageError("Native source changed")
        segment_id = segment.id
        await conn.execute(segments.update().where(target).values(through=n, byte_count=segment.byte_count + size))
    seq = await store._event(conn, session, rid, REFERENCE, dict(key, n=n), boot_id, source)
    await conn.execute(parts.insert().values(**store._audit, session_id=sid, segment_id=segment_id,
                                             seq=seq, n=n, text=text, byte_count=size))
    return seq


async def hydrate(conn, sid, rows, policy):
    references = [row.seq for row in rows if row.event_type == REFERENCE]
    starts = [row.seq for row in rows if row.event_type == "thinking.started"]
    by_seq = {}
    if references:
        query = select_segments().add_columns(parts.c.seq, parts.c.n, parts.c.text).join(
            parts, parts.c.segment_id == segments.c.id).where(parts.c.session_id == sid,
                segments.c.session_id == sid, parts.c.seq.in_(references))
        by_seq = {item.seq: item for item in await conn.execute(query)}
    by_start = {}
    if starts:
        query = select_segments().where(segments.c.session_id == sid, segments.c.start_seq.in_(starts))
        by_start = {item.start_seq: item for item in await conn.execute(query)}
    for row in rows:
        if row.event_type == "thinking.delta":
            row.payload.update(text="", body_status="status_only")
        elif row.event_type == "thinking.started":
            row.payload.update(status(by_start.get(row.seq), policy))
        elif row.event_type == REFERENCE:
            part = by_seq.get(row.seq)
            if part is None or (part.run_no, part.reply_id, part.block_index, part.n) != (
                    row.run_no, row.payload["reply_id"], row.payload["block_index"], row.payload["n"]):
                return False
            info = status(part, policy)
            row.payload.update(info, text=part.text if info["body_status"] == "available" else "",
                               _public_source="native-v1")
            if not row.payload["text"]:
                row.payload.pop("n", None)
    return True


async def page(conn, run, reply, index, after, through, policy):
    query = select_segments().where(segments.c.run_id == run["id"], segments.c.session_id == run["session_id"],
                                    segments.c.reply_id == reply, segments.c.block_index == index)
    segment = (await conn.execute(query)).one_or_none()
    if segment is None:
        raise Missing
    info = status(segment, policy)
    result = dict(info, parts=[], next_after=0, through=0)
    if info["body_status"] != "available":
        return result
    if not after <= through <= segment.through:
        raise Missing
    query = sa.select(parts.c.n, parts.c.seq, parts.c.text, parts.c.byte_count).where(
        parts.c.segment_id == segment.id, parts.c.n > after, parts.c.n <= through).order_by(parts.c.n).limit(64)
    result.update(next_after=after, through=through)
    size = 0
    for part in await conn.execute(query):
        if size + part.byte_count > 65536:
            break
        if part.n != result["next_after"] + 1:
            raise StorageError("Missing native batch")
        result["parts"].append(dict(n=part.n, seq=part.seq, text=part.text))
        result["next_after"] = part.n
        size += part.byte_count
    if after < through and not result["parts"]:
        raise StorageError("Missing native prefix")
    if segment.expires_at <= now_ms():
        return dict(body_status="expired", parts=[], through=0, next_after=0)
    return result


async def sweep(store):
    """Delete at most 512 expired batches per transaction under the session write lock."""
    async with store._write() as conn:
        query = sa.select(segments).where(segments.c.created_by == store.app_id,
            segments.c.cleaned_seq.is_(None), segments.c.expires_at <= now_ms()).order_by(
            segments.c.expires_at, segments.c.id).limit(1)
        item = (await conn.execute(query)).first()
        if not item:
            return False
        await conn.execute(sa.select(sessions.c.id).where(sessions.c.id == item.session_id).with_for_update())
        seqs = list(await conn.scalars(sa.select(parts.c.seq).where(
            parts.c.segment_id == item.id).order_by(parts.c.n).limit(513)))
        complete = len(seqs) <= 512
        seqs = seqs[:512]
        values = dict(proof=None)
        if seqs:
            await conn.execute(events.delete().where(events.c.session_id == item.session_id,
                events.c.event_type == REFERENCE, events.c.seq.in_(seqs)))
            await conn.execute(parts.delete().where(parts.c.segment_id == item.id, parts.c.seq.in_(seqs)))
        if complete:
            values["cleaned_seq"] = max(seqs, default=item.start_seq + item.through)
        await conn.execute(segments.update().where(segments.c.id == item.id).values(**values))
        return True


async def cleanup(store):
    log = logging.getLogger(__name__)
    while True:
        try:
            while await sweep(store):
                await asyncio.sleep(0.05)
        except Exception:
            log.warning("Thinking cleanup interrupted, retrying in 60 seconds")
        await asyncio.sleep(60)
