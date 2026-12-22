import io
import json
import unittest
from contextlib import redirect_stderr

from app.framework.runtime.observation_log import console_logging, emit


class ObservationLogTests(unittest.IsolatedAsyncioTestCase):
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
