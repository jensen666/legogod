# -*- coding: utf-8 -*-
"""标准测试集（M01–M20 + R01–R10）审计与冻结清单工具（方案 01）。

职责：
  1. 只读复用 tools/e2e_cases_mode20.py（M 简单/复杂）与 tools/e2e_cases_r.py（R 压力复核）
     的冻结案例单源，不复制原文、不改题、不放宽阈值；
  2. 生成 30 题冻结清单：题号、分组、原文 SHA-256、目标块数、断言版本、盲评可接受主体名称、
     逐题检查项；输出附件目录下 `标准测试集清单.json` / `.md`；
  3. 运行并记录 `python -m tools.e2e_cases_mode20 --audit`、`python -m tools.e2e_cases_r --audit`
     的审计范围、退出码、输出与异常；
  4. `--check` 复核冻结清单与当前案例/断言代码一致（断言版本或原文变化即失败，须重新冻结并说明）。

断言版本口径：对断言链路相关源码（断言器、检查器注册表、案例文件及其只读依赖的案例池）按固定
顺序计算逐文件 SHA-256 与聚合 SHA-256，标识形如 `m-assert-v1-<聚合前12位>`。生产规则
（统一校验/模型哈希等 legogod 代码）由轮次 environment.json 的 codeHead 与报告锁定，不混入断言
版本，避免与本清单“断言器文件内容哈希”口径混淆。

盲评：本轮按用户决定不执行盲评；清单只为 30 题各自预定义 2–4 个“盲评可接受主体名称”，
供未来 3 人独立盲评（至少 2 人写出预设名称）判定主体辨识度使用，不产生任何视觉分。

用法：
    python -m tools.shape_manifest --audit    # 只跑审计并打印范围/异常
    python -m tools.shape_manifest --write    # 生成/刷新清单 JSON 与 MD（含审计快照）
    python -m tools.shape_manifest --check    # 校验已提交清单与当前代码一致（冻结复核）
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

try:  # 私有部署的本地路径配置（公开版无此模块时用中性默认、不要求内部文档）
    from tools import _private_config
except Exception:  # noqa: BLE001
    _private_config = None

from tools import e2e_assert_mode20, e2e_assert_new20  # noqa: E402
from tools.e2e_cases_mode20 import (  # noqa: E402
    FROZEN_DESC_SHA256, M_CASES, M_TARGET_TOLERANCE, M_TIER_COUNTS,
    audit_m_cases, case_hash as m_case_hash, parse_target_blocks as m_parse_target,
)
from tools.e2e_cases_r import (  # noqa: E402
    R_CASES, R_TARGET_TOLERANCE, audit_r_cases,
    parse_target_blocks as r_parse_target,
)

CASE_SET_ID = "shape-bench-30-v1"
SCHEMA_VERSION = "shape-manifest/1"
FROZEN_ON = "2026-12-15"  # 方案日期即冻结日
ATTACH_DIR = getattr(_private_config, "ATTACH_DIR", "") or os.path.join(ROOT, "artifacts", "shape-manifest")
MANIFEST_JSON = os.path.join(ATTACH_DIR, "标准测试集清单.json")
MANIFEST_MD = os.path.join(ATTACH_DIR, "标准测试集清单.md")
REQUIREMENT_DOC = getattr(_private_config, "REQUIREMENT_DOC", "") or ""
HISTORY_REL = os.path.join("artifacts", "e2e-20", "20261114-1332-mode20-paired")

# 断言链路源码（相对仓库根）；M/R 共用通用断言链，再各加自己的断言器与案例文件。
ASSERT_COMMON_FILES = (
    "tools/e2e_assert.py", "tools/e2e_assert_20.py", "tools/e2e_assert_g.py",
    "tools/e2e_assert_new20.py", "tools/e2e_cases_20.py", "tools/e2e_cases_g.py",
    "tools/e2e_cases_new20.py",
)
ASSERT_M_FILES = ASSERT_COMMON_FILES + (
    "tools/e2e_assert_mode20.py", "tools/e2e_cases_mode20.py",
)
ASSERT_R_FILES = ASSERT_COMMON_FILES + (
    "tools/e2e_assert_r.py", "tools/e2e_cases_r.py",
)

# 盲评可接受主体名称（每例 2–4 个，首项为规范名）：未来盲评中评审员写出任一并经归一匹配命中即算。
# 名称按题意预定义，不按任何生成结果调整；不同题可共享近义名称（盲评逐题独立进行，题内唯一即可）。
BLIND_ACCEPTABLE_SUBJECTS = {
    "M01": ["两层小房", "两层小楼", "小房子", "坡顶小屋"],
    "M02": ["站立小狗", "小狗", "狗狗", "站着的狗"],
    "M03": ["单孔小桥", "小桥", "拱桥", "单拱桥"],
    "M04": ["红色小汽车", "小汽车", "汽车", "红色轿车"],
    "M05": ["两层小塔楼", "小塔楼", "塔楼", "两层塔楼"],
    "M06": ["小树", "一棵树", "树木", "小树苗"],
    "M07": ["小帆船", "帆船", "小船", "帆船模型"],
    "M08": ["坐姿小猫", "小猫", "坐着的猫", "猫咪"],
    "M09": ["小飞机", "飞机", "客机"],
    "M10": ["站姿机器人", "机器人", "人形机器人", "站着的机器人"],
    "M11": ["中世纪城堡", "城堡", "古堡", "城池"],
    "M12": ["三桅大帆船", "大帆船", "三桅帆船", "帆船"],
    "M13": ["三孔石拱桥", "石拱桥", "三孔桥", "拱桥"],
    "M14": ["云梯消防车", "消防车", "云梯车", "救火车"],
    "M15": ["大象", "非洲象", "大象模型"],
    "M16": ["埃菲尔铁塔", "铁塔", "巴黎铁塔", "法国铁塔"],
    "M17": ["悉尼歌剧院", "歌剧院", "贝壳歌剧院", "悉尼贝壳歌剧院"],
    "M18": ["游乐摩天轮", "摩天轮", "观览车"],
    "M19": ["潜水艇", "潜艇", "常规动力潜艇"],
    "M20": ["航天飞机组合体", "航天飞机", "航天飞机发射系统", "航天飞机发射组合体"],
    "R01": ["螺旋壳蜗牛", "蜗牛", "带壳蜗牛", "背壳蜗牛"],
    "R02": ["伞盖水母", "水母", "海蜇"],
    "R03": ["独角仙", "甲虫", "独角甲虫", "兜虫"],
    "R04": ["书房台灯", "台灯", "桌灯", "照明灯"],
    "R05": ["手摇纺车", "纺车", "老式纺车", "纺纱车"],
    "R06": ["实验室天平", "天平", "托盘天平", "双盘天平"],
    "R07": ["小型喷泉", "喷泉", "水池喷泉"],
    "R08": ["老式座钟", "座钟", "摆钟", "时钟"],
    "R09": ["桌面风铃", "风铃", "风铃摆件"],
    "R10": ["倒挂树懒", "树懒", "倒挂的树懒", "树獭"],
}

BLIND_PROTOCOL = (
    "3 名评审独立查看匿名、随机排序的同规格多视图，不看题目与路线；"
    "先写主体名称，再打 1–5 分美观度；至少 2 人写出该题预设的可接受主体名称才算主体可辨；"
    "美观度取每件 3 人中位数。无成品不进入盲评、不编造视觉分。"
)


def _sha256_file(path):
    """文件内容 SHA-256（十六进制）。

    行尾先归一为 LF 再计算：断言版本标识要跨机器可比，而工作区可能是 CRLF、
    仓库里是 LF，按原始字节哈希会把纯行尾差异误报成「断言链变了」。
    """
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        data = f.read()
    digest.update(data.replace(b"\r\n", b"\n"))
    return digest.hexdigest()


def compute_assertion_version(kind, root=ROOT):
    """计算 M 或 R 的断言版本：逐文件哈希 + 按固定文件顺序聚合的 SHA-256。"""
    kind = str(kind).upper()
    if kind not in ("M", "R"):
        raise ValueError(f"未知断言集合：{kind}")
    files = ASSERT_M_FILES if kind == "M" else ASSERT_R_FILES
    hashes = {}
    for rel in files:
        path = os.path.join(root, rel)
        if not os.path.isfile(path):
            raise FileNotFoundError(f"断言链路文件缺失：{rel}")
        hashes[rel] = _sha256_file(path)
    canonical = "".join(f"{rel}:{hashes[rel]}\n" for rel in files)
    aggregate = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return {
        "id": f"{kind.lower()}-assert-v1-{aggregate[:12]}",
        "set": kind,
        "algorithm": "sha256",
        "normalization": "行尾归一为 LF 后按原始字节计算（跨 CRLF/LF 工作区可比）",
        "aggregateRule": "sha256(按固定文件顺序拼接 '<相对路径>:<文件sha256>\\n')",
        "aggregateSha256": aggregate,
        "files": hashes,
        "fileCount": len(files),
    }


def _blind_entry(case_id, canonical_subject):
    """取某题盲评主体名并校验 2–4 个、非空、题内唯一、包含规范名。"""
    names = list(BLIND_ACCEPTABLE_SUBJECTS.get(case_id) or [])
    if not 2 <= len(names) <= 4:
        raise ValueError(f"{case_id} 盲评可接受主体名称必须 2–4 个，实际 {len(names)}")
    if len(set(names)) != len(names) or any(not str(n).strip() for n in names):
        raise ValueError(f"{case_id} 盲评可接受主体名称存在空值或重复")
    if canonical_subject not in names:
        raise ValueError(f"{case_id} 盲评可接受主体名称未包含规范主体名 {canonical_subject!r}")
    return names


def _case_item(case, kind, version_id):
    """把案例单源条目规范化为清单条目（字段名固定，供报告/评价器/测试引用）。"""
    cid = case["id"]
    desc = case.get("desc") or ""
    digest = m_case_hash(case) if kind == "M" else hashlib.sha256(desc.encode("utf-8")).hexdigest()
    frozen = FROZEN_DESC_SHA256.get(cid) if kind == "M" else case.get("desc_sha256")
    tier = case.get("tier") or "压力复核"
    group = f"M-{tier}" if kind == "M" else "R-压力复核"
    subject = case.get("name") if kind == "M" else case.get("subject")
    parsed = (m_parse_target if kind == "M" else r_parse_target)(desc)
    item = {
        "id": cid, "set": kind, "group": group, "tier": tier,
        "name": case.get("name"), "subject": subject,
        "desc": desc, "descSha256": digest,
        "descFrozenMatch": digest == frozen,
        "targetBlocks": int(case.get("target_blocks") or 0),
        "targetParsedFromDesc": parsed,
        "targetFrozenMatch": parsed == case.get("target_blocks"),
        "targetTolerance": (M_TARGET_TOLERANCE if kind == "M" else R_TARGET_TOLERANCE),
        "assertionVersion": version_id,
        "blindAcceptableSubjects": _blind_entry(cid, subject),
        "requireParts": [str(p[0]) for p in (case.get("require_parts") or [])],
        "checks": [str(spec[0]) for spec in (case.get("checks") or [])],
    }
    for key in ("min_parts", "min_solid_parts", "min_voxels", "min_ops", "complexity", "stress"):
        if key in case:
            item[key] = case[key]
    return item


def _check_manifest_structure(cases, versions):
    """结构自检：ID/分组/唯一性/哈希/目标块数/盲评名/检查项可解析。返回问题列表。"""
    problems = []
    ids = [c["id"] for c in cases]
    expect = [f"M{i:02d}" for i in range(1, 21)] + [f"R{i:02d}" for i in range(1, 11)]
    if ids != expect:
        problems.append(f"题号不是 M01–M20 + R01–R10 的 30 个唯一题号：{ids}")
    groups = {}
    for c in cases:
        groups[c["group"]] = groups.get(c["group"], 0) + 1
        if not c["descFrozenMatch"]:
            problems.append(f"{c['id']} 原文哈希与冻结常量不一致（原文被改动）")
        if not c["targetFrozenMatch"]:
            problems.append(f"{c['id']} 原文解析目标块数 {c['targetParsedFromDesc']} != 目标 {c['targetBlocks']}")
        if c["assertionVersion"] != versions[c["set"]]["id"]:
            problems.append(f"{c['id']} 断言版本引用不一致")
        resolver = e2e_assert_mode20.resolve_check if c["set"] == "M" else e2e_assert_new20.resolve_check
        missing = [name for name in c["checks"] if resolver(name) is None]
        if missing:
            problems.append(f"{c['id']} 检查项无法解析：{missing}")
        if not c["requireParts"] or not c["checks"]:
            problems.append(f"{c['id']} require_parts 或 checks 为空")
    want_groups = {"M-简单": 10, "M-复杂": 10, "R-压力复核": 10}
    if groups != want_groups:
        problems.append(f"分组数量 {groups} != {want_groups}")
    if len({c["name"] for c in cases}) != len(cases):
        problems.append("案例名称不唯一")
    if len({c["desc"] for c in cases}) != len(cases):
        problems.append("需求原文不唯一")
    return problems


def _historical_usage(root=ROOT):
    """扫描历史产物，记录 M/R 已用轮次与 descHash 一致性（只读；无产物时返回空并说明）。"""
    out = {"M": {"rounds": [], "armsChecked": 0, "descHashMismatches": []},
           "R": {"rounds": [], "cases": {}, "descHashMismatches": []}}
    m_rounds, r_rounds, r_cases = set(), set(), {}
    frozen_m = FROZEN_DESC_SHA256
    r_frozen = {c["id"]: c["desc_sha256"] for c in R_CASES}
    for path in sorted(glob.glob(os.path.join(root, "artifacts", "e2e-20", "*", "M*", "*", "M*.json"))):
        parts = os.path.relpath(path, root).replace("\\", "/").split("/")
        if len(parts) < 6:
            continue
        try:
            data = json.load(open(path, encoding="utf-8"))
        except (OSError, ValueError):
            continue
        cid = data.get("case")
        if cid not in frozen_m:
            continue
        m_rounds.add(parts[2])
        out["M"]["armsChecked"] += 1
        if data.get("descHash") and data["descHash"] != frozen_m[cid]:
            out["M"]["descHashMismatches"].append(parts[5])
    for path in sorted(glob.glob(os.path.join(root, "artifacts", "e2e-20", "*", "R??.json"))):
        parts = os.path.relpath(path, root).replace("\\", "/").split("/")
        try:
            data = json.load(open(path, encoding="utf-8"))
        except (OSError, ValueError):
            continue
        cid = data.get("case")
        if cid not in r_frozen:
            continue
        r_rounds.add(parts[2])
        r_cases.setdefault(cid, set()).add(parts[2])
        if data.get("descHash") and data["descHash"] != r_frozen[cid]:
            out["R"]["descHashMismatches"].append(parts[3])
    out["M"]["rounds"] = sorted(m_rounds)
    out["R"]["rounds"] = sorted(r_rounds)
    out["R"]["cases"] = {cid: sorted(rounds) for cid, rounds in sorted(r_cases.items())}
    out["note"] = ("历史产物只读统计；R 组已用于 2026-11-14 几何契约 A/B 等轮次，"
                   "不得称为从未见过的新题；缺少 artifacts 的干净检出下轮次为空。")
    return out


def _run_cli_audit(module, root=ROOT, env_extra=None):
    """以子进程运行 `python -m <module> --audit`，返回命令、退出码与输出（不抛异常）。"""
    import re
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    if env_extra:
        env.update(env_extra)
    cmd = [sys.executable, "-m", module, "--audit"]
    try:
        proc = subprocess.run(cmd, cwd=root, env=env, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=300)
        code, stdout, stderr = proc.returncode, proc.stdout.strip(), proc.stderr.strip()
    except Exception as exc:  # noqa: BLE001 - 审计失败要可读记录，不静默
        code, stdout, stderr = -1, "", f"{type(exc).__name__}: {exc}"
    suffix = ""
    if env_extra:
        suffix = "（" + "，".join(f"{k}={v}" for k, v in env_extra.items()) + "）"
    out = {"command": f"python -m {module} --audit{suffix}", "module": module,
           "exitCode": code, "stdout": stdout, "stderr": stderr}
    out["stdoutLines"] = len(stdout.splitlines())
    out["docMatches"] = ("需求文档表格逐字一致" in stdout) if "e2e_cases_mode20" in module else None
    if "e2e_cases_r" in module:
        m = re.search(r"历史需求 (\d+) 条、模型名称/特征 (\d+) 条、既有案例池 (\d+) 例", stdout)
        if m:
            out["scope"] = {"historyDescs": int(m.group(1)), "historyNames": int(m.group(2)),
                            "casePool": int(m.group(3))}
        out["conflicts"] = len(re.findall(r"^\[冲突\]", stdout, re.M))
        out["conflictIds"] = re.findall(r"^\[冲突\] (\S+)", stdout, re.M)
        out["cleanBaseline"] = "未执行完整新颖性审计" in stdout
    return out


def _parse_r_cli(block):
    """从 R 组 --audit 输出解析结构化结论（避免重复跑一次耗时约 30s 的模块审计）。"""
    block = block or {}
    stdout = block.get("stdout") or ""
    conflict_ids = block.get("conflictIds")
    if conflict_ids is None:
        conflict_ids = re.findall(r"^\[冲突\] (\S+)", stdout, re.M)
    clean_baseline = bool(block.get("cleanBaseline")) if "cleanBaseline" in block else ("未执行完整新颖性审计" in stdout)
    scope = block.get("scope") or {}
    ok = block.get("exitCode") == 0 and not conflict_ids and not clean_baseline
    return {"ok": ok, "conflicts": [{"id": cid} for cid in conflict_ids],
            "corpus": {"descs": scope.get("historyDescs"), "names": scope.get("historyNames")},
            "pools": {"count": scope.get("casePool")}, "usedCleanBaseline": clean_baseline}


def build_audit(root=ROOT, cli_runner=None):
    """运行两项 --audit 并汇总范围/异常（cli_runner 可注入，便于测试离线复现）。"""
    runner = cli_runner or (lambda module, env_extra=None: _run_cli_audit(module, root, env_extra))
    m_audit = audit_m_cases()
    m_cli = runner("tools.e2e_cases_mode20", None)
    doc_path = os.path.join(root, REQUIREMENT_DOC)
    m_doc_cli = None
    if os.path.isfile(doc_path):
        m_doc_cli = runner("tools.e2e_cases_mode20", {"LEGO_REQUIREMENT_DOC": REQUIREMENT_DOC})
    r_cli = runner("tools.e2e_cases_r", None)
    r_audit = _parse_r_cli(r_cli)
    cases = [_case_item(c, "M", compute_assertion_version("M", root)["id"]) for c in M_CASES]
    cases += [_case_item(c, "R", compute_assertion_version("R", root)["id"]) for c in R_CASES]
    versions = {"M": compute_assertion_version("M", root), "R": compute_assertion_version("R", root)}
    problems = _check_manifest_structure(cases, versions)
    historical = _historical_usage(root)
    anomalies = []
    if m_audit.get("doc_matches") is None:
        if m_doc_cli and m_doc_cli.get("exitCode") == 0:
            anomalies.append(
                "默认运行 `python -m tools.e2e_cases_mode20 --audit` 时未设置 LEGO_REQUIREMENT_DOC，"
                "需求文档逐字核对未执行（doc_matches=None）；本次另以 "
                f"LEGO_REQUIREMENT_DOC={REQUIREMENT_DOC} 补跑通过，故 20 例原文与需求表格逐字一致。")
        else:
            anomalies.append("需求文档逐字核对未执行（LEGO_REQUIREMENT_DOC 未设置且文档不可用），"
                             "仅能确认原文哈希与冻结常量一致，不能宣称与需求表格逐字一致。")
    if historical["R"]["rounds"]:
        anomalies.append(
            "R01–R10 已用于历史实验轮次（" + "、".join(historical["R"]["rounds"])
            + "）；按方案不得称为从未见过的新题。R 组 --audit 的新颖性口径已排除本组自身历史产物。")
    if historical["M"]["descHashMismatches"] or historical["R"]["descHashMismatches"]:
        anomalies.append("历史记录 descHash 与冻结原文哈希不一致："
                         f"M={historical['M']['descHashMismatches'][:5]}，"
                         f"R={historical['R']['descHashMismatches'][:5]}")
    for item in (m_audit.get("problems") or []):
        anomalies.append(f"M 审计问题：{item}")
    for item in (r_audit.get("conflicts") or []):
        anomalies.append(f"R 审计冲突：{item}")
    anomalies.extend(f"清单结构问题：{p}" for p in problems)
    ok = (not m_audit.get("problems") and not r_audit.get("conflicts") and not problems
          and m_cli.get("exitCode") == 0 and r_cli.get("exitCode") == 0
          and (m_doc_cli is None or m_doc_cli.get("exitCode") == 0))
    return {
        "recordedOn": FROZEN_ON,
        "ok": ok,
        "scope": {
            "M": {"cases": 20, "ids": "M01–M20", "checks": "数量/ID 连续/档位简单10+复杂10/desc 非空与结尾/"
                                               "冻结哈希/目标块数解析/require_parts 与 checks 非空/名称与原文唯一/"
                                               "需求文档表格逐字核对（需 LEGO_REQUIREMENT_DOC）"},
            "R": {"cases": 10, "ids": "R01–R10", "checks": "冻结哈希与目标块数自检/主题与原文新颖性审计"
                                               "（历史语料+模型名称/特征+C/H/G/N 案例池；排除本组自身产物）"},
            "structure": "30 唯一题号、分组 M-简单10/M-复杂10/R-压力复核10、盲评主体名 2–4 个、"
                         "检查项全部可解析、断言版本引用一致",
        },
        "m": {"moduleAudit": {"ok": m_audit.get("ok"), "problems": m_audit.get("problems") or [],
                              "count": m_audit.get("count"), "tierCounts": m_audit.get("tier_counts"),
                              "docMatches": m_audit.get("doc_matches")},
              "cli": m_cli, "cliWithRequirementDoc": m_doc_cli},
        "r": {"cli": r_cli, "parsed": {"ok": r_audit.get("ok"),
                                        "conflicts": r_audit.get("conflicts") or [],
                                        "corpus": r_audit.get("corpus"), "pools": r_audit.get("pools"),
                                        "usedCleanBaseline": r_audit.get("usedCleanBaseline")}},
        "structureProblems": problems,
        "historicalUsage": historical,
        "anomalies": anomalies,
    }


def build_manifest(root=ROOT, include_audit=True, cli_runner=None):
    """构建冻结清单（确定性：日期固定、键序固定；仅 audit 段是运行快照）。"""
    versions = {"M": compute_assertion_version("M", root), "R": compute_assertion_version("R", root)}
    cases = [_case_item(c, "M", versions["M"]["id"]) for c in M_CASES]
    cases += [_case_item(c, "R", versions["R"]["id"]) for c in R_CASES]
    groups = {}
    for c in cases:
        groups[c["group"]] = groups.get(c["group"], 0) + 1
    manifest = {
        "schemaVersion": SCHEMA_VERSION,
        "caseSetId": CASE_SET_ID,
        "frozenOn": FROZEN_ON,
        "source": {
            "M": {"file": "tools/e2e_cases_mode20.py", "cases": "M01–M20", "tierCounts": M_TIER_COUNTS,
                  "requirementDoc": REQUIREMENT_DOC},
            "R": {"file": "tools/e2e_cases_r.py", "cases": "R01–R10",
                  "subjectField": "subject"},
            "assertions": {"M": "tools/e2e_assert_mode20.py", "R": "tools/e2e_assert_r.py"},
            "history": "artifacts/e2e-20/20261114-1332-mode20-paired（历史 40 臂，只读）",
        },
        "summary": {
            "total": len(cases), "bySet": {"M": 20, "R": 10}, "byGroup": groups,
            "targetBlocks": {
                "M": {"min": min(c["targetBlocks"] for c in cases if c["set"] == "M"),
                      "max": max(c["targetBlocks"] for c in cases if c["set"] == "M")},
                "R": {"min": min(c["targetBlocks"] for c in cases if c["set"] == "R"),
                      "max": max(c["targetBlocks"] for c in cases if c["set"] == "R")},
            },
            "blindNames": {"cases": len(cases),
                           "minPerCase": min(len(c["blindAcceptableSubjects"]) for c in cases),
                           "maxPerCase": max(len(c["blindAcceptableSubjects"]) for c in cases)},
        },
        "assertionVersions": versions,
        "blindReview": {
            "executed": False,
            "status": "本轮未执行（用户已决定本轮盲评先不做）",
            "protocol": BLIND_PROTOCOL,
            "acceptableSubjectsSource": "tools/shape_manifest.py:BLIND_ACCEPTABLE_SUBJECTS",
            "note": "清单只预定义可接受主体名称供未来盲评使用；本轮不产生视觉分或主体辨识度结论，"
                    "评价器中盲评指标标“待盲评/不可判定”，不得伪造或补 0。",
        },
        "cases": cases,
        "freezeRule": (
            "清单冻结后不得按结果改题、换题或放宽阈值；如需变更原文/目标块数/断言/盲评可接受名称，"
            "必须重新生成清单并在报告说明变更与原因。`python -m tools.shape_manifest --check` "
            "在断言链路文件或案例原文变化时失败。断言版本只覆盖 tools 下断言链与案例文件；"
            "统一校验/模型哈希等生产规则由轮次 environment.json 的 codeHead 锁定。"),
    }
    if include_audit:
        manifest["audit"] = build_audit(root, cli_runner=cli_runner)
    return manifest


def core_view(manifest):
    """清单核心（不含运行快照 audit 段），用于 --check 逐字段比对。"""
    return {k: v for k, v in manifest.items() if k != "audit"}


def _fmt_short_hash(digest, n=16):
    return f"{digest[:n]}…" if digest else "—"


def render_markdown(manifest):
    """把清单渲染为可读 Markdown（字段与 JSON 一一对应，含审计范围/异常与复核命令）。"""
    lines = []
    add = lines.append
    add("# 标准测试集冻结清单（M01–M20 + R01–R10）")
    add("")
    add(f"> 冻结日期：{manifest['frozenOn']}　清单 ID：`{manifest['caseSetId']}`　"
        f"Schema：`{manifest['schemaVersion']}`  ")
    add("> 用途：实施方案《2026-12-15-造型生成质量与技术路线对照方案》01 项；"
        "对应结构化清单 [`标准测试集清单.json`](标准测试集清单.json)。  ")
    add(f"> 历史证据（只读）：`{HISTORY_REL.replace(os.sep, '/')}/`（40 臂）；"
        "R 组历史轮次见 §五。  ")
    add("> 盲评：**本轮未执行**（用户决定本轮盲评先不做）；清单只预定义“盲评可接受主体名称”。")
    add("")
    add("## 一、集合总览")
    add("")
    add("| 分组 | 数量 | 用途 | 源文件 |")
    add("|---|---:|---|---|")
    add("| M-简单（M01–M10） | 10 | 检查基本轮廓、颜色、数量与位置 | `tools/e2e_cases_mode20.py` |")
    add("| M-复杂（M11–M20） | 10 | 检查多部件比例、开洞、悬挑和组合关系 | `tools/e2e_assert_mode20.py` |")
    add("| R-压力复核（R01–R10） | 10 | 候选方案冻结后才跑，不参与本轮调参 | `tools/e2e_cases_r.py` / `tools/e2e_assert_r.py` |")
    add(f"| 合计 | {manifest['summary']['total']} | 30 个唯一题号 | — |")
    add("")
    add("**冻结纪律**：以案例文件中的原文、目标块数、部位及逐题检查为准；不另写同名需求；"
        "冻结后不得按结果改题、换题或放宽阈值。" + manifest["freezeRule"])
    add("")
    add("## 二、30 题冻结清单")
    add("")
    add("| 题号 | 分组 | 名称 | 主体 | 目标块数 | 断言版本 | 盲评可接受主体名称（2–4 个） |")
    add("|---|---|---|---|---:|---|---|")
    for c in manifest["cases"]:
        add(f"| {c['id']} | {c['group']} | {c['name']} | {c['subject']} | {c['targetBlocks']} | "
            f"`{c['assertionVersion']}` | {'、'.join(c['blindAcceptableSubjects'])} |")
    add("")
    add("### 2.1 需求原文与 SHA-256（逐字冻结）")
    add("")
    add("| 题号 | 原文 SHA-256（sha256(utf-8(desc))） | 需求原文（逐字） |")
    add("|---|---|---|")
    for c in manifest["cases"]:
        add(f"| {c['id']} | `{c['descSha256']}` | {c['desc'].replace('|', '｜')} |")
    add("")
    add("### 2.2 逐题检查项")
    add("")
    add("| 题号 | 目标块数容差 | 部位数 | 检查数 | 检查项（顺序同案例文件） |")
    add("|---|---:|---:|---:|---|")
    for c in manifest["cases"]:
        add(f"| {c['id']} | ≥{c['targetTolerance']:.0%} | {len(c['requireParts'])} | {len(c['checks'])} | "
            f"{', '.join(c['checks'])} |")
    add("")
    add("### 2.3 目标块数分布")
    add("")
    tb = manifest["summary"]["targetBlocks"]
    add(f"- M 组：{tb['M']['min']}–{tb['M']['max']} 块；R 组：{tb['R']['min']}–{tb['R']['max']} 块。")
    add("- 规模达标冻结门槛：`bricks / targetBlocks >= 0.5`（M 与 R 各自常量一致）；"
        "门槛只是下限，不等于“接近目标”，评价器另报 `abs(实际-目标)/目标`。")
    add("")
    add("## 三、断言版本")
    add("")
    add("断言版本 = 断言链路相关源码按固定顺序的逐文件 SHA-256 与聚合 SHA-256；"
        "任一断言器、检查器注册表、案例文件或只读依赖的案例池变化都会改变版本。")
    add("")
    add("| 集合 | 版本标识 | 聚合 SHA-256 | 文件数 |")
    add("|---|---|---|---:|")
    for kind in ("M", "R"):
        v = manifest["assertionVersions"][kind]
        add(f"| {kind} | `{v['id']}` | `{v['aggregateSha256']}` | {v['fileCount']} |")
    add("")
    for kind in ("M", "R"):
        v = manifest["assertionVersions"][kind]
        add(f"**{kind} 断言版本文件**（`{v['id']}`）：")
        add("")
        add("| 文件 | SHA-256 |")
        add("|---|---|")
        for rel, digest in v["files"].items():
            add(f"| `{rel}` | `{digest}` |")
        add("")
    add("> 生产规则（统一校验 `legogod/validate.py`、模型哈希 `legogod/workflow_artifacts.py`、"
        "目标块数解析 `legogod/plan_scale.py` 等）不混入断言版本；冻结确认轮次需在 "
        "`environment.json` 锁定 `codeHead`，与本清单一起构成冻结配置。")
    add("")
    add("## 四、盲评可接受主体名称（供未来盲评预定义）")
    add("")
    add(f"**协议**：{BLIND_PROTOCOL}")
    add("")
    add("- 本节名称用于未来盲评的“主体辨识度”判定：3 名评审先各自写下主体名称，"
        "与本题预设名称归一匹配（去空白/标点，包含或相等）命中 ≥2 人即主体可辨。")
    add("- 名称按需求原文预定义，**不按任何生成结果调整**；本轮不执行盲评、不产生视觉分，"
        "评价体系中该维度标“待盲评/不可判定”，不得伪造或补 0。")
    add("- 不同题可共享近义名称（如“帆船”同时出现在 M07/M12、“拱桥”在 M03/M13）；"
        "盲评逐题独立进行，题内名称唯一即可，不影响判定。")
    add("")
    add("| 题号 | 规范主体名 | 可接受主体名称 |")
    add("|---|---|---|")
    for c in manifest["cases"]:
        add(f"| {c['id']} | {c['subject']} | {'、'.join(c['blindAcceptableSubjects'])} |")
    add("")
    audit = manifest.get("audit") or {}
    if audit:
        lines.extend(_render_audit_md(audit))
    add("## 六、冻结与复核")
    add("")
    add("```powershell")
    add("python -m tools.shape_manifest --audit    # 只跑两项 --audit 并打印范围/异常")
    add("python -m tools.shape_manifest --write    # 重新生成清单 JSON 与 MD（变更后须说明原因）")
    add("python -m tools.shape_manifest --check    # 校验已提交清单与当前案例/断言代码一致")
    add("# 退出码：0=一致；1=原文/断言/清单漂移")
    add("```")
    add("")
    add("- `--check` 比对清单核心（不含 `audit` 运行快照），并复跑模块级审计；"
        "若断言链路文件被修改，断言版本变化，`--check` 必须失败并重新冻结。")
    add("- 本清单不改变任何案例文件、断言器或生产默认值；只读历史 artifacts。")
    add("")
    return "\n".join(lines) + "\n"


def _render_audit_md(audit):
    """渲染审计记录小节（命令、范围、结果、异常、历史使用）。"""
    lines = ["## 五、审计记录（运行快照）", ""]
    add = lines.append
    add(f"- 记录日期：{audit.get('recordedOn')}；审计结论："
        + ("**通过**" if audit.get("ok") else "**存在异常**"))
    add(f"- 默认命令：`python -m tools.e2e_cases_mode20 --audit`、`python -m tools.e2e_cases_r --audit`；"
        "另补跑带 `LEGO_REQUIREMENT_DOC` 的 M 组审计以覆盖需求文档逐字核对。")
    add("")
    add("### 5.1 审计范围")
    add("")
    for key in ("M", "R"):
        scope = (audit.get("scope") or {}).get(key) or {}
        add(f"- **{key} 组**：{scope.get('cases')} 例（{scope.get('ids')}）；{scope.get('checks')}")
    add(f"- **清单结构**：{(audit.get('scope') or {}).get('structure')}")
    add("")
    add("### 5.2 命令与结果")
    add("")
    add("| 命令 | 退出码 | 关键输出 |")
    add("|---|---:|---|")
    for label, block in (("M 默认", (audit.get("m") or {}).get("cli")),
                         ("M + 需求文档", (audit.get("m") or {}).get("cliWithRequirementDoc")),
                         ("R", (audit.get("r") or {}).get("cli"))):
        if not block:
            add(f"| {label} | — | 未执行（缺少文档/环境） |")
            continue
        out = (block.get("stdout") or "").replace("\n", "<br>").replace("|", "｜")
        add(f"| `{block.get('command')}` | {block.get('exitCode')} | {out[:400]} |")
    add("")
    r_scope = (audit.get("r") or {}).get("cli", {}).get("scope") or {}
    if r_scope:
        add(f"- R 组审计基准语料：历史需求 {r_scope.get('historyDescs')} 条、"
            f"模型名称/特征 {r_scope.get('historyNames')} 条、既有案例池 {r_scope.get('casePool')} 例；"
            f"冲突 {((audit.get('r') or {}).get('cli') or {}).get('conflicts', 0)} 例。")
        add("- 语料快照随仓库 artifacts 变化（其他轮次运行后会增长）；R 组审计排除本组自身历史产物，"
            "避免自己跑过的案例被自己判成“已存在”。")
        add("")
    hist = audit.get("historicalUsage") or {}
    add("### 5.3 历史使用与哈希一致性")
    add("")
    m_hist, r_hist = hist.get("M") or {}, hist.get("R") or {}
    add(f"- M 组历史运行轮次：{'、'.join(m_hist.get('rounds') or []) or '无'}；"
        f"核对历史单例 {m_hist.get('armsChecked', 0)} 臂的 `descHash`，"
        f"不一致 {len(m_hist.get('descHashMismatches') or [])} 条。")
    add(f"- R 组历史运行轮次：{'、'.join(r_hist.get('rounds') or []) or '无'}；"
        f"核对历史单例 `descHash` 不一致 {len(r_hist.get('descHashMismatches') or [])} 条。")
    add("- **R 组不得称为从未见过的新题**：上表轮次证明 R01–R10 已用于历史实验；"
        "本清单只冻结其原文/目标块数/断言，不宣称新颖。")
    add("")
    add("### 5.4 异常与说明")
    add("")
    if audit.get("anomalies"):
        for item in audit["anomalies"]:
            add(f"- {item}")
    else:
        add("- 无。")
    add("")
    return lines


def write_manifest(manifest, json_path=MANIFEST_JSON, md_path=MANIFEST_MD):
    """写出清单 JSON 与 Markdown（自动创建附件目录）。"""
    os.makedirs(os.path.dirname(json_path), exist_ok=True)
    with open(json_path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)
        f.write("\n")
    with open(md_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(render_markdown(manifest))
    return json_path, md_path


def _diff_core(expected, actual, prefix=""):
    """递归比较清单核心字段，返回差异路径列表（只报叶子路径，便于定位）。"""
    diffs = []
    if isinstance(expected, dict) and isinstance(actual, dict):
        for key in sorted(set(expected) | set(actual)):
            path = f"{prefix}.{key}" if prefix else key
            if key not in expected:
                diffs.append(f"{path}: 清单多出字段")
            elif key not in actual:
                diffs.append(f"{path}: 清单缺少字段")
            else:
                diffs.extend(_diff_core(expected[key], actual[key], path))
    elif isinstance(expected, list) and isinstance(actual, list):
        if len(expected) != len(actual):
            diffs.append(f"{prefix}: 列表长度 {len(actual)} != {len(expected)}")
        else:
            for i, (e, a) in enumerate(zip(expected, actual)):
                diffs.extend(_diff_core(e, a, f"{prefix}[{i}]"))
    elif expected != actual:
        diffs.append(f"{prefix}: 当前值 {str(actual)[:80]!r} != 冻结值 {str(expected)[:80]!r}")
    return diffs


def check_manifest(json_path=MANIFEST_JSON, md_path=MANIFEST_MD, root=ROOT, cli_runner=None,
                   run_audits=True):
    """冻结复核：清单核心与当前案例/断言代码一致、审计通过、MD 存在且含全部题号。

    run_audits=False 时只校验冻结核心与 MD（测试/快速核对用）；默认复跑 R 组 --audit
    （历史语料审计约 30s），保证清单未与新颖性审计结论漂移。
    """
    problems = []
    if not os.path.isfile(json_path):
        return {"ok": False, "problems": [f"清单不存在：{json_path}"]}
    try:
        committed = json.load(open(json_path, encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {"ok": False, "problems": [f"清单读取失败：{exc}"]}
    if "audit" not in committed:
        problems.append("清单缺少 audit 审计记录段（请重新运行 --write）")
    expected = build_manifest(root, include_audit=False, cli_runner=cli_runner)
    diffs = _diff_core(expected, core_view(committed))
    problems.extend(f"清单与当前代码/原文不一致：{d}" for d in diffs[:20])
    if len(diffs) > 20:
        problems.append(f"另有 {len(diffs) - 20} 处差异未列出")
    m_audit = audit_m_cases()
    problems.extend(f"M 审计问题：{p}" for p in (m_audit.get("problems") or []))
    if run_audits:
        runner = cli_runner or (lambda module, env_extra=None: _run_cli_audit(module, root, env_extra))
        r_info = _parse_r_cli(runner("tools.e2e_cases_r", None))
        if not r_info["ok"]:
            problems.append("R 组 --audit 未通过：" + (
                "存在撞题冲突 " + str([c["id"] for c in r_info["conflicts"]])
                if r_info["conflicts"] else "缺少历史语料或审计失败"))
    if not os.path.isfile(md_path) or os.path.getsize(md_path) <= 0:
        problems.append(f"清单 Markdown 缺失或为空：{md_path}")
    else:
        text = open(md_path, encoding="utf-8").read()
        missing = [c["id"] for c in expected["cases"] if c["id"] not in text]
        if missing:
            problems.append(f"清单 Markdown 缺少题号：{missing}")
    return {"ok": not problems, "problems": problems, "caseCount": expected["summary"]["total"]}


def main(argv=None):
    """CLI：--audit / --write / --check；默认打印摘要。"""
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    parser = argparse.ArgumentParser(description="标准测试集审计与冻结清单（方案 01）")
    parser.add_argument("--audit", action="store_true", help="只运行两项 --audit 并打印范围/异常")
    parser.add_argument("--write", action="store_true", help="生成/刷新清单 JSON 与 MD")
    parser.add_argument("--check", action="store_true", help="校验已提交清单与当前代码一致")
    parser.add_argument("--json-out", default=None, help="--audit/默认模式额外输出 JSON 到指定路径")
    args = parser.parse_args(argv)
    if args.audit:
        audit = build_audit()
        if args.json_out:
            with open(args.json_out, "w", encoding="utf-8") as f:
                json.dump(audit, f, ensure_ascii=False, indent=2)
        print(f"审计结论：{'通过' if audit['ok'] else '存在异常'}")
        print("范围：M01–M20（20 例）+ R01–R10（10 例）；两项 --audit CLI + 需求文档补充核对 + 清单结构自检")
        for label, block in (("M 默认", audit["m"]["cli"]),
                             ("M+文档", audit["m"]["cliWithRequirementDoc"]),
                             ("R", audit["r"]["cli"])):
            if block:
                print(f"  [{label}] exit={block['exitCode']} {block['command']}")
        for item in audit["anomalies"]:
            print("  异常/说明：", item)
        return 0 if audit["ok"] else 1
    if args.write:
        manifest = build_manifest()
        json_path, md_path = write_manifest(manifest)
        print(f"已写出：{json_path}")
        print(f"已写出：{md_path}")
        print(f"共 {manifest['summary']['total']} 例；审计：{'通过' if manifest['audit']['ok'] else '存在异常'}")
        for item in manifest["audit"]["anomalies"]:
            print("  异常/说明：", item)
        return 0 if manifest["audit"]["ok"] else 1
    if args.check:
        result = check_manifest()
        if result["ok"]:
            print(f"冻结清单复核通过：{result['caseCount']} 例题号/原文/目标块数/断言版本/盲评主体名与当前代码一致；审计通过。")
            return 0
        print("冻结清单复核失败：")
        for item in result["problems"]:
            print(" -", item)
        return 1
    manifest = build_manifest(include_audit=False)
    print(json.dumps({"caseSetId": manifest["caseSetId"], "frozenOn": manifest["frozenOn"],
                      "total": manifest["summary"]["total"], "byGroup": manifest["summary"]["byGroup"],
                      "assertionVersions": {k: v["id"] for k, v in manifest["assertionVersions"].items()}},
                     ensure_ascii=False, indent=2))
    print("用法：--audit / --write / --check")
    return 0


if __name__ == "__main__":
    sys.exit(main())
