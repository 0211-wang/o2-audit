"""审计 B-ITER-04 的隐藏集纪律：策略路径不得读取隐藏标签或逐条反馈。

检查对象（参与候选产物与判定的「策略路径」）：

* ``src/pipeline.py``、``src/iteration.py``、``src/versions.py``、``plugins/*.py``
* ``team_a.py``、``team_a_graphics.py``、``team_a_iteration.py``

三类禁止项：

1. 策略路径出现隐藏集文件名或目录（``audit_gold``、``references``、``regression``、
   ``final``、``hidden``）——迭代与判定只允许读反馈包与修复集输入。
2. 判定器（``team_a.py``、``team_a_graphics.py``、``src/pipeline.py``）读取教师反馈字段
   （``teacher_proposal``/``teacher_source``）——反馈只能进入迭代决策，不得影响判定。
3. 迭代决策器（``team_a_iteration.py``）做文件读写——决策器必须纯函数，证据与反馈都由
   调用方传入，避免它自己去找隐藏集。

用法::

    python -B tools/check_hidden_discipline.py [--root .] [--json]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]

#: 参与产物选择或判定的策略路径（相对仓库根）。
POLICY_GLOBS = (
    "src/iteration.py",
    "src/pipeline.py",
    "src/versions.py",
    "src/evaluation.py",
    "plugins/*.py",
    "team_a.py",
    "team_a_graphics.py",
    "team_a_iteration.py",
)

#: 隐藏集线索：命中即视为可能读取隐藏标签。插件与 evaluate 由执行器传入 references，
#: 属于冻结评估批次的一部分；风险在于「策略路径自己去按名字找隐藏集」。
HIDDEN_PATTERN = re.compile(r"audit_gold|['\"]references[/\\]|['\"]references['\"]|regression_|hidden_|final_(?:set|labels?)")
#: 适用隐藏集线索的策略文件（迭代 + 判定路径）。
HIDDEN_SCOPE = ("src/iteration.py", "src/pipeline.py", "team_a.py", "team_a_graphics.py", "team_a_iteration.py")
#: 教师反馈字段：判定路径不得读取。
FEEDBACK_PATTERN = re.compile(r"teacher_proposal|teacher_source")
#: 文件读写：纯决策器不得使用。
IO_PATTERN = re.compile(r"\bopen\s*\(|read_text|read_bytes|json\.load\s*\(|Path\([^)]*\)\.(?:read|open)")

#: 判定器文件（不得读反馈字段）。
JUDGE_FILES = ("team_a.py", "team_a_graphics.py", "src/pipeline.py")
#: 纯决策器文件（不得做文件读写）。
PURE_DECIDER_FILES = ("team_a_iteration.py",)


def policy_files(root: Path) -> list[Path]:
    found = []
    for pattern in POLICY_GLOBS:
        if "*" in pattern:
            found.extend(sorted(root.glob(pattern)))
        else:
            path = root / pattern
            if path.is_file():
                found.append(path)
    return found


def audit(root: Path) -> dict:
    findings = []
    files = policy_files(root)
    if not files:
        findings.append({"path": str(root), "line": 0, "reason": "策略路径一个文件都没找到"})
    for path in files:
        relative = path.relative_to(root).as_posix()
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if relative in HIDDEN_SCOPE and HIDDEN_PATTERN.search(line):
                findings.append({"path": relative, "line": number, "reason": "出现隐藏集线索", "text": line.strip()[:160]})
            if relative in JUDGE_FILES and FEEDBACK_PATTERN.search(line):
                findings.append({"path": relative, "line": number, "reason": "判定路径读取教师反馈", "text": line.strip()[:160]})
            if relative in PURE_DECIDER_FILES and IO_PATTERN.search(line):
                findings.append({"path": relative, "line": number, "reason": "决策器做文件读写", "text": line.strip()[:160]})
    return {
        "passed": not findings,
        "root": str(root),
        "files": [path.relative_to(root).as_posix() for path in files],
        "findings": findings,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="审计隐藏集纪律（B-ITER-04）")
    parser.add_argument("--root", type=Path, default=PROJECT)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    if not root.is_dir():
        print("根目录不存在：%s" % root, file=sys.stderr)
        return 2
    report = audit(root)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print("隐藏集纪律审计：%s" % ("通过" if report["passed"] else "发现 %d 处问题" % len(report["findings"])))
        for finding in report["findings"]:
            print("  %s:%s %s" % (finding["path"], finding["line"], finding["reason"]))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
