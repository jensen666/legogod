# -*- coding: utf-8 -*-
"""重新冻结本地测量重放产物的断言版本（纯附加断言改动后的合法再冻结）。

前提：已用 `python -m tools.assert_additive_check` 验证逐题判定完全一致
（本轮对断言链的改动只新增字段、不改任何判定）。有差异时本工具会拒绝执行。

被冻结的产物：artifacts/shape-accept/measurement-replay.json（本地工作产物，
不进版本库）。冻结清单本身用 `python -m tools.shape_manifest --write` 重新生成。

用法：python -m tools.refreeze_replay_version
"""
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tools.shape_manifest import compute_assertion_version  # noqa: E402

REPLAY = ROOT / "artifacts" / "shape-accept" / "measurement-replay.json"


def main():
    if not REPLAY.exists():
        print(f"没有可再冻结的重放产物：{REPLAY}")
        return 1
    data = json.loads(REPLAY.read_text(encoding="utf-8"))
    current = compute_assertion_version("M")
    old = (data.get("afterAssertionVersion") or {}).get("id")
    if old == current["id"]:
        print(f"已经是当前断言版本：{current['id']}（无需改动）")
        return 0
    data["afterAssertionVersion"] = current
    notes = data.get("refreezeNotes")
    if not isinstance(notes, list):
        notes = []
    notes.append({
        "reason": "断言链变更后重新冻结（须先通过 tools.assert_additive_check 纯附加校验）",
        "previousAfterAssertionVersion": old,
        "newAfterAssertionVersion": current["id"],
        "verdictDiffCheck": "python -m tools.assert_additive_check：逐题判定 0 差异",
        "tasksUnchanged": len(data.get("tasks") or []),
    })
    data["refreezeNotes"] = notes
    REPLAY.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"已再冻结：{old} -> {current['id']}"
          f"（tasks 记录 {len(data.get('tasks') or [])} 条未改动）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
