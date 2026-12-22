"""One event-loop-owned observation per accepted run."""
import asyncio
from dataclasses import replace
from datetime import UTC, datetime
from time import monotonic
from uuid import uuid4

from .contracts import ObservationSnapshot, ObservationStep, RunStore
from .errors import BudgetExceeded
from .observation_log import emit


def elapsed(start):
    return max(0, int((monotonic() - start) * 1000))


class RunObservation:
    def __init__(self, store: RunStore, *, app_name, app_version, template_version, agent_id,
                 session_id, run_id, token_limit=None, write_timeout=1.0, capacity=64):
        self.store = store
        self.started = monotonic()
        self.run_id = run_id
        self.app_version = app_version
        self.template_version = template_version
        self.identity = dict(app_name=app_name, app_version=app_version, template_version=template_version,
                             agent_id=agent_id, session_id=session_id, run_id=run_id)
        self.snapshot = ObservationSnapshot(**self.identity, started_at=datetime.now(UTC), revision=0,
                                            token_limit=token_limit)
        self.timeout_seconds = write_timeout
        self.capacity = capacity
        self.pending = set()
        self.known_fields = 0
        self.sequence = 0
        # Serialize optional transactions per run to avoid competing for the connection pool.
        self.writer = asyncio.Lock()
        self.log("run.started", stage="dispatch")
        self._submit()

    def log(self, event, **fields):
        emit(event, **self.identity, **fields)

    def timeout(self, stage, elapsed_ms):
        self.log("run.timeout", level="WARNING", stage=stage, elapsed_ms=elapsed_ms)

    def configure(self, token_limit):
        limit = self.snapshot.token_limit
        if token_limit is not None and (limit is None or token_limit < limit):
            self.snapshot = replace(self.snapshot, token_limit=token_limit)
            self._submit()

    def check_budget(self):
        current = self.snapshot
        total = (current.input_tokens or 0) + (current.output_tokens or 0)
        if current.token_limit is not None and total >= current.token_limit:
            raise BudgetExceeded()

    def model(self, meta, *, parent_step_id=None):
        return _ModelCall(self, meta, parent_step_id)

    def _next(self):
        self.sequence += 1
        return self.sequence

    def start_step(self, kind, *, parent_step_id=None):
        return _Step(self, kind, parent_step_id)

    async def step(self, record):
        self.log("step.ended", step_id=record.step_id, stage=record.kind, status=record.status,
                 elapsed_ms=record.duration_ms, reason=record.reason)
        self._submit(record)

    def _gap(self):
        if self.snapshot.details_complete:
            self.snapshot = replace(self.snapshot, details_complete=False)
            self.log("observation.incomplete", level="WARNING", stage="observation")

    def _submit(self, step=None):
        if self.snapshot.finished_at:
            return
        if len(self.pending) >= self.capacity:
            self._gap()
            return
        self.snapshot = replace(self.snapshot, revision=self.snapshot.revision + 1)
        if step:
            step = replace(step, revision=self.snapshot.revision)
        deadline = asyncio.get_running_loop().time() + self.timeout_seconds
        task = asyncio.create_task(self._write(self.snapshot, step, deadline))
        self.pending.add(task)
        task.add_done_callback(self.pending.discard)

    async def _write(self, snapshot, step, deadline):
        try:
            async with asyncio.timeout_at(deadline), self.writer:
                await self.store.save_observation(snapshot, step)
        except Exception:
            self._gap()

    async def cancel(self):
        tasks = tuple(self.pending)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def end(self, committed_status, *, stage=None):
        if self.snapshot.finished_at:
            return
        duration = elapsed(self.started)
        self.snapshot = replace(self.snapshot, finished_at=datetime.now(UTC), duration_ms=duration)
        self.log("run.ended", status=committed_status, stage=stage or "commit", elapsed_ms=duration)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.timeout_seconds
        try:
            if self.pending:
                # Leave room for the final absolute counters even if a detail write stalls.
                _, unfinished = await asyncio.wait(self.pending, timeout=self.timeout_seconds * 0.8)
                if unfinished:
                    self._gap()
        finally:
            await self.cancel()
        self.snapshot = replace(self.snapshot, revision=self.snapshot.revision + 1)
        await self._write(self.snapshot, None, deadline)


class _Step:
    def __init__(self, obs, kind, parent_step_id):
        self.obs = obs
        self.step_id = uuid4().hex
        self.started = monotonic()
        self.record = ObservationStep(step_id=self.step_id, kind=kind, parent_step_id=parent_step_id,
                                      started_at=datetime.now(UTC), seq=obs._next(), revision=0, status="running")

    async def close(self, status, *, reason=None, resources=None):
        if not self.record.finished_at:
            self.record = replace(self.record, status=status, reason=reason, resources=resources or {},
                                  finished_at=datetime.now(UTC), duration_ms=elapsed(self.started))
            await self.obs.step(self.record)


class _ModelCall:
    def __init__(self, obs, meta, parent_step_id):
        self.obs = obs
        self.meta = meta
        self.parent = parent_step_id
        self.model_call_id = uuid4().hex
        self.record = None
        self.closed = False

    def check_budget(self):
        self.obs.check_budget()

    def sent(self):
        if self.record or self.closed:
            return
        self.started = monotonic()
        current = self.obs.snapshot
        number = current.model_calls + 1
        self.obs.snapshot = replace(current, model_calls=number,
                                    usage_state="partial" if self.obs.known_fields else "unknown")
        self.record = ObservationStep(
            step_id=self.model_call_id, kind="model", parent_step_id=self.parent,
            seq=self.obs._next(), revision=0, status="running", started_at=datetime.now(UTC),
            resources={**self.meta, "model_call_seq": number},
        )
        self.obs.log("model.started", model_call_id=self.model_call_id, stage="model")
        self.obs._submit(self.record)

    def progress(self):
        if self.record and not self.closed and self.record.first_response_ms is None:
            self.record = replace(self.record, first_response_ms=elapsed(self.started))

    def usage(self, input_tokens, output_tokens):
        if not self.record or self.closed:
            return
        current = self.obs.snapshot
        changes, totals = {}, {}
        for key, value in (("input_tokens", input_tokens), ("output_tokens", output_tokens)):
            previous = getattr(self.record, key)
            if type(value) is not int or value < 0 or previous == value:
                continue
            self.obs.known_fields += int(previous is None)
            changes[key] = value
            totals[key] = (getattr(current, key) or 0) + value - (previous or 0)
        if changes:
            state = "complete" if self.obs.known_fields == 2 * current.model_calls else "partial"
            self.obs.snapshot = replace(current, **totals, usage_state=state)
            self.record = replace(self.record, **changes)
            self.obs._submit(self.record)

    async def close(self, outcome, *, reason=None):
        if self.closed:
            return
        self.closed = True
        if self.record:
            self.record = replace(self.record, status=outcome, reason=reason, finished_at=datetime.now(UTC),
                                  duration_ms=elapsed(self.started))
            self.obs.log("model.ended", model_call_id=self.model_call_id, stage="model", status=outcome,
                         reason=reason, elapsed_ms=self.record.duration_ms,
                         first_response_ms=self.record.first_response_ms)
            self.obs._submit(self.record)
