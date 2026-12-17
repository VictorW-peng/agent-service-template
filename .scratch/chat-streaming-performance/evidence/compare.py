"""Recheck the raw streaming comparisons and print the acceptance tables."""

import json
import math
import statistics as st
from pathlib import Path

path = Path(__file__).parent


def collect(filename, scenario, interval):
    rows = [
        json.loads(line)
        for line in (path / filename).read_text(encoding="utf-8-sig").splitlines()
    ]
    group = {}
    for r in rows:
        if r["scenario"] != scenario:
            continue
        assert (
            r["status"] == "completed"
            and r["interval"] == interval
            and r["count"] == 100
            and r["db"] == "postgres"
        )
        raw = r["raw"]
        assert raw["committed"] == "".join(f"M{n:04d}." for n in range(1, 101))
        for k in ("sent", "sse", "visible"):
            assert (
                len(raw[k]) == 100
                and sorted(raw[k]) == raw[k]
                and all(math.isfinite(t) for t in raw[k])
            )
        m = dict(**r["metrics"], **r["stats"])
        lag = sorted(t - s for s, t in zip(raw["sent"], raw["visible"]))
        assert abs(m["p95"] - lag[94]) < 0.01
        assert abs(m["tail"] - (raw["visible"][-1] - raw["sent"][-1])) < 0.01
        assert m["terminalGap"] >= 0 and raw["ended"] > 0
        assert abs(m["terminalGap"] - (raw["terminal"] - raw["visible"][-1])) < 0.01
        assert abs(m["first"] - (raw["visible"][0] - raw["sent"][0])) < 0.01
        assert abs(m["sseFirst"] - (raw["sse"][0] - raw["sent"][0])) < 0.01
        assert (
            abs(
                m["maxGap"]
                - max(t - s for s, t in zip(raw["visible"], raw["visible"][1:]))
            )
            < 0.01
        )
        if r["stage"] == "candidate":
            assert 0 < m["bodyWrites"] < 100 and 0 <= m["bodyEventReads"] < 100
        m["pace"] = (raw["sent"][-1] - raw["sent"][0]) / 99
        m["error"] = (
            max(c["error"] for c in r["clock"])
            + abs(r["clock"][0]["offset"] - r["clock"][1]["offset"]) / 2
        )
        m["trial"] = r["trial"]
        group.setdefault((r["history"], r["windows"], r["delay"]), []).append(m)
    assert set(group) == {
        (h, w, d) for h in (0, 16001) for w in (1, 5) for d in (0, 50)
    }
    for key, rs in group.items():
        assert [r["trial"] for r in rs] == [0, 1, 2, 3]
        group[key] = {
            k: (max if k == "error" else st.median)(r[k] for r in rs[1:]) for k in rs[0]
        }
    return group


def compare(name, base, candidate, scenario, interval):
    before = collect(base, scenario, interval)
    after = collect(candidate, scenario, interval)
    print("## " + name + "\n")
    print(
        "数值从基线到候选版，延迟单位为毫秒。写入为正文事务数，补读为正文期间的事件读取次数。\n"
    )
    print("| 历史 | 窗口 | 额外等待 | 网页 P95 | 末段滞后 | 写入 | 补读 |")
    print("|---|---:|---:|---:|---:|---:|---:|")
    for key in sorted(before, key=lambda x: (-x[2], x[0], x[1])):
        a, b = before[key], after[key]
        if key[-1]:
            assert min(a[k] - b[k] for k in ("p95", "tail")) > a["error"] + b["error"]
        assert b["bodyWrites"] < 100 and b["bodyEventReads"] < 100
        print(
            "|",
            "长历史" if key[0] else "新会话",
            "|",
            key[1],
            "|",
            key[2],
            "|",
            " | ".join(f"{a[k]:.1f} → {b[k]:.1f}" for k in ("p95", "tail")),
            "|",
            f"{a['bodyWrites']} → {b['bodyWrites']} | {a['bodyEventReads']} → {b['bodyEventReads']} |",
        )
    print("\n### 各组的端到端观测值\n")
    print(
        "每列取三次正式样本的中位数，误差取最大值。单位为毫秒。准备耗时从点击发送或发起 API 追问开始，包含等待订阅就绪的时间，计至模型实际发出首段。\n"
    )
    print(
        "| 版本 | 字数 | 窗口 | 额外等待 | 实际间隔 | 准备 | SSE 首段 | 网页首段 | 最长停顿 | 末段至终态 | 误差 |"
    )
    print("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for key in sorted(before, key=lambda x: (-x[2], x[0], x[1])):
        for stage, data in [("基线", before), ("候选", after)]:
            print(
                "|",
                stage,
                "|",
                key[0],
                "|",
                key[1],
                "|",
                key[2],
                "|",
                " | ".join(
                    f"{data[key][k]:.2f}"
                    for k in (
                        "pace",
                        "modelWait",
                        "sseFirst",
                        "first",
                        "maxGap",
                        "terminalGap",
                        "error",
                    )
                ),
                "|",
            )


if __name__ == "__main__":
    print("# PostgreSQL 流式输出对照\n")
    print(
        "对照条件与计时方法见[联合验收记录](README.md)。网页 P95 和末段滞后分别取三次正式样本的中位数。\n"
    )
    compare("20 毫秒间隔", "baseline.jsonl", "verified.jsonl", "matrix", 20)
    print()
    compare("1 毫秒间隔", "baseline-dense.jsonl", "verified.jsonl", "dense-matrix", 1)
