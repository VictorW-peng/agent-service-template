import io
import json
import unittest
from contextlib import redirect_stderr

from app.framework.runtime.errors import DatabaseUnavailable
from app.framework.runtime.observation_log import console_logging, emit
from app.framework.runtime.recovery import commit_with_retry


class ObservationLogTests(unittest.IsolatedAsyncioTestCase):
    async def test_unstructured_event_cannot_be_serialized_as_a_record(self):
        stream = io.StringIO()
        with redirect_stderr(stream):
            async with console_logging():
                emit({"user_id": "private", "input": "private"})
        self.assertEqual(stream.getvalue(), "")

    async def test_retry_reports_only_run_and_safe_failure_class(self):
        attempts = iter([False, True])

        async def commit(rid):
            if not next(attempts):
                raise DatabaseUnavailable("private")
            return "completed"

        stream = io.StringIO()
        with redirect_stderr(stream):
            async with console_logging():
                self.assertEqual(await commit_with_retry(commit, "r"), "completed")
        record = json.loads(stream.getvalue())
        self.assertEqual((record["run_id"], record["event"], record["reason"]),
                         ("r", "run.retry", "database_unavailable"))
        self.assertNotIn("private", stream.getvalue())

    async def test_overlapping_apps_emit_one_line_with_only_public_identifiers(self):
        stream = io.StringIO()
        with redirect_stderr(stream):
            async with console_logging():
                async with console_logging():
                    emit("model.ended", run_id="r", model_call_id="m", status="failed", elapsed_ms=0,
                         input="private\ntext", user_id="private-user", tokens=10,
                         reason=ValueError("private"), tool_name={"name": "private"})
                emit("run.ended", run_id="r", status="failed")
            emit("run.ended", level="WARNING", run_id="after-shutdown")
        first, last = map(json.loads, stream.getvalue().splitlines())
        self.assertTrue(first.pop("time"))
        self.assertEqual(first, {"level": "INFO", "event": "model.ended", "run_id": "r",
                                 "model_call_id": "m", "status": "failed", "elapsed_ms": 0})
        self.assertEqual(last["event"], "run.ended")
