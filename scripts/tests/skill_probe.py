"""Run inside the backend container and observe calls through the web proxy."""
import json
import sys
import threading
from http.server import HTTPServer

from image_probe import Model, turn


class SkillModel(Model):
    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        names = {t["function"]["name"] for t in payload.get("tools", [])}
        step = len(observations)
        observations.append(str(payload["messages"][-1]["content"]))
        if step == 0:
            assert names == ({"discover_capabilities"} if skill else set()), names
            assert not skill or f"Skill({skill})" not in str(payload["messages"])
        if step == 1:
            assert f"Skill({skill})" in str(payload["messages"][0])
        if step == 2 and pause:
            assert f"body-{version}" in observations[-1]
            print("selected", flush=True)
            assert input() == "continue"
        if step < len(calls):
            name, arguments = calls[step]
            assert name in names, names
            call = dict(index=0, id=f"call-{step}", type="function",
                        function=dict(name=name, arguments=json.dumps(arguments)))
            self.reply({"role": "assistant", "tool_calls": [call]}, "tool_calls")
        else:
            self.reply({"role": "assistant", "content": "checked"}, "stop")


if __name__ == "__main__":
    skill, version, pause, failure = json.loads(sys.argv[1])
    observations = []
    calls = [
        ("discover_capabilities", {"mode": "find", "kind": "skill", "query": skill}),
        ("Skill", {"skill": skill}),
        ("read_skill_file", {"skill": skill, "path": "guide.md"}),
        ("run_skill_script", {"skill": skill, "script": "measure.py", "arguments": {}}),
    ] if skill else []
    with HTTPServer(("127.0.0.1", 18743), SkillModel) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        statuses = ["error" if failure else "success"] if skill else []
        run = turn("check", tool_statuses=statuses)
        assert run["answer"] == "checked"
        if skill:
            initial, discovered, body, guide, result = observations
            assert f"body-{version}" not in discovered
            assert f"body-{version}" in body and f"guide-{version}" in guide, observations
            assert (failure or f"template-{version}/script-{version}/dependency-{version}") in result, result
            assert not failure or "script-" not in result, result
        print(run["run_id"])
