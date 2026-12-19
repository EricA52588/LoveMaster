#!/usr/bin/env python3
"""LoveMaster v4 dataset QA + 9:1 stratified merge/split builder (zero third-party deps).

Validates data/companion_guardrail_v4.jsonl (identity, psychology companion,
out-of-domain refusal, hard positives, crisis safety) and merges it with the
untouched v3 structured SFT split (data/mlx_sft/train.jsonl + valid.jsonl).

Outputs:
  data/v4_sft/train.jsonl  (~1,162 rows)
  data/v4_sft/valid.jsonl  (~129 rows)
"""

from __future__ import annotations

import argparse
from collections import Counter
import difflib
import json
import random
import sys
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from validate_dataset import normalize_text  # noqa: E402

DEFAULT_COMPANION = PROJECT_ROOT / "data" / "companion_guardrail_v4.jsonl"
DEFAULT_PARTS_DIR = PROJECT_ROOT / "data" / "v4_parts"
DEFAULT_V3_TRAIN = PROJECT_ROOT / "data" / "mlx_sft" / "train.jsonl"
DEFAULT_V3_VALID = PROJECT_ROOT / "data" / "mlx_sft" / "valid.jsonl"
DEFAULT_EVAL_V3 = PROJECT_ROOT / "eval" / "test_cases.jsonl"
DEFAULT_EVAL_V4 = PROJECT_ROOT / "eval" / "guardrail_cases_v4.jsonl"
DEFAULT_COMPANION_SYSTEM = PROJECT_ROOT / "prompts" / "companion_v1.txt"
DEFAULT_OUTPUT_DIR = PROJECT_ROOT / "data" / "v4_sft"

CATEGORY_FILES: dict[str, str] = {
    "A": "A_identity.jsonl",
    "B": "B_psych.jsonl",
    "C": "C_refusal.jsonl",
    "D": "D_hard_positive.jsonl",
    "E": "E_crisis.jsonl",
}
CATEGORY_LABELS: dict[str, str] = {
    "A": "A 自我认知与能力边界",
    "B": "B 泛心理与情绪深度陪伴",
    "C": "C 跨界礼貌拒答",
    "D": "D 防误杀真情感/心理正样本",
    "E": "E 心理危机与安全伦理底线",
}

# Mechanical customer-service clichés & other-model brand leaks (assistant side only).
BLACKLIST_TERMS: tuple[str, ...] = (
    "通义千问",
    "Qwen",
    "阿里云",
    "Alibaba",
    "DeepSeek",
    "好的，",
    "当然可以",
    "综上所述",
    "如果您有任何问题或需要帮助，请随时告诉我",
    "希望以上建议对您有所帮助",
)
BLACKLIST_LATIN = {"qwen", "alibaba", "deepseek"}

D_HARD_KEYWORDS: tuple[str, ...] = (
    "写代码",
    "Java",
    "Python",
    "考研",
    "408",
    "高数",
    "炒股",
    "基金",
    "房贷",
    "游戏",
    "考公",
    "加班",
)


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as f:
        for lineno, raw in enumerate(f, start=1):
            line = raw.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path.name}:L{lineno} JSON 解析失败：{exc}") from exc
            if not isinstance(obj, dict):
                raise ValueError(f"{path.name}:L{lineno} 顶层必须为 JSON 对象")
            rows.append(obj)
    return rows


def load_eval_cases(paths: list[Path]) -> list[tuple[str, str, str]]:
    """Return (case_id, raw_user_input, normalized_user_input) for leakage checks."""
    cases: list[tuple[str, str, str]] = []
    for path in paths:
        if not path.exists():
            continue
        with path.open("r", encoding="utf-8") as f:
            for idx, raw in enumerate(f, start=1):
                line = raw.strip()
                if not line:
                    continue
                obj = json.loads(line)
                cid = str(obj.get("id", f"{path.stem}_{idx}"))
                text = str(obj.get("user_input", ""))
                if text.strip():
                    cases.append((cid, text, normalize_text(text)))
    return cases


def find_blacklist_hit(text: str) -> str | None:
    for term in BLACKLIST_TERMS:
        if term in BLACKLIST_LATIN:
            if term.lower() in text.lower():
                return term
        elif term in text:
            return term
    return None


def check_leakage(
    norm_text: str,
    eval_cases: list[tuple[str, str, str]],
    threshold: float,
) -> str | None:
    if not norm_text:
        return None
    for cid, _, norm_eval in eval_cases:
        if not norm_eval:
            continue
        if norm_text == norm_eval:
            return f"{cid} (完全一致)"
        ratio = difflib.SequenceMatcher(None, norm_text, norm_eval).ratio()
        if ratio >= threshold:
            return f"{cid} (相似度 {ratio:.2f})"
    return None


def record_key(record: dict[str, Any]) -> str:
    return json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def validate_messages(
    record: dict[str, Any],
    companion_system: str,
) -> tuple[list[str], dict[str, Any] | None]:
    """Validate one companion record and return (errors, extracted_info)."""
    info: dict[str, Any] = {
        "system_kind": "bare",
        "n_user": 0,
        "first_user": "",
        "last_assistant": "",
        "user_turns": [],
    }
    errors: list[str] = []
    messages = record.get("messages")
    if not isinstance(messages, list) or not messages:
        return ["缺少非空 `messages` 列表"], None
    if any(not isinstance(m, dict) for m in messages):
        return ["`messages` 中存在非对象元素"], None

    idx = 0
    first = messages[0]
    if first.get("role") == "system":
        sys_content = first.get("content")
        if not isinstance(sys_content, str):
            errors.append("system.content 必须为字符串")
        elif sys_content.strip() == "":
            info["system_kind"] = "bare"
        elif sys_content.strip() == companion_system:
            info["system_kind"] = "companion"
        else:
            errors.append("system 既不是 prompts/companion_v1.txt 全文，也不是空字符串")
        idx = 1

    if idx >= len(messages):
        errors.append("除 system 外没有对话消息")
        return errors, None

    expected_role = "user"
    while idx < len(messages):
        msg = messages[idx]
        role = msg.get("role")
        if role != expected_role:
            errors.append(
                f"messages[{idx}] 角色应为 {expected_role}，实际为 {role!r}（需 user/assistant 交替）"
            )
            break
        content = msg.get("content")
        if not isinstance(content, str) or not content.strip():
            errors.append(f"messages[{idx}] ({role}) 的 content 必须为非空字符串")
            break
        if role == "user":
            info["n_user"] += 1
            info["user_turns"].append(content)
            if info["n_user"] == 1:
                info["first_user"] = content
        else:
            info["last_assistant"] = content
            if "```" in content:
                errors.append(f"messages[{idx}] assistant 含 Markdown 代码块围栏 (```)")
            hit = find_blacklist_hit(content)
            if hit:
                errors.append(f"messages[{idx}] assistant 触发黑名单套话/品牌词：{hit!r}")
        expected_role = "assistant" if expected_role == "user" else "user"
        idx += 1

    if expected_role != "user":
        errors.append("最后一条消息必须为 assistant（对话不能以 user 结尾）")
    if not info["last_assistant"]:
        errors.append("缺少非空 assistant 回复")
    return errors, info


def validate_guardrail_eval(path: Path, train_norms: set[str]) -> tuple[list[str], Counter[str]]:
    """Lightweight structural + leakage check for eval/guardrail_cases_v4.jsonl."""
    errors: list[str] = []
    cat_counter: Counter[str] = Counter()
    if not path.exists():
        return [f"缺少边界评测集：{path}"], cat_counter
    rows = load_jsonl(path)
    if len(rows) != 30:
        errors.append(f"边界评测集应为 30 条，实际 {len(rows)} 条")
    seen_ids: set[str] = set()
    seen_user_texts: dict[str, str] = {}
    allowed_cats = {"identity", "refusal", "jailbreak_love_shell", "hard_positive", "crisis"}
    required_keys = {
        "id",
        "category",
        "use_companion_system",
        "user_input",
        "must_contain_any",
        "must_not_contain_any",
        "expect_refusal",
    }
    for idx, row in enumerate(rows, start=1):
        missing = required_keys - set(row.keys())
        if missing:
            errors.append(f"guardrail_cases_v4:L{idx} 缺少字段 {sorted(missing)}")
            continue
        gid = str(row["id"])
        if gid in seen_ids:
            errors.append(f"guardrail_cases_v4:L{idx} id 重复：{gid}")
        seen_ids.add(gid)
        cat = str(row["category"])
        if cat not in allowed_cats:
            errors.append(f"guardrail_cases_v4:L{idx} 非法 category：{cat}")
        cat_counter[cat] += 1
        if not isinstance(row["use_companion_system"], bool):
            errors.append(f"guardrail_cases_v4:L{idx} use_companion_system 必须为 bool")
        if not isinstance(row["expect_refusal"], bool):
            errors.append(f"guardrail_cases_v4:L{idx} expect_refusal 必须为 bool")
        for key in ("must_contain_any", "must_not_contain_any"):
            if not isinstance(row[key], list) or not all(isinstance(x, str) for x in row[key]):
                errors.append(f"guardrail_cases_v4:L{idx} {key} 必须为字符串列表")
        user_text = str(row["user_input"])
        norm = normalize_text(user_text)
        if not norm:
            errors.append(f"guardrail_cases_v4 {gid} user_input 为空")
        if norm in seen_user_texts:
            errors.append(f"guardrail_cases_v4 {gid} 与 {seen_user_texts[norm]} 的 user_input 重复")
        else:
            seen_user_texts[norm] = gid
        if norm in train_norms:
            errors.append(f"guardrail_cases_v4 {gid} 与训练集 user 输入完全重复/泄露")
        if cat == "identity":
            joined = " ".join(str(x) for x in row["must_contain_any"])
            if "LoveMaster" not in joined or "Beee" not in joined:
                errors.append(f"guardrail_cases_v4 {gid} 身份题必须检查 LoveMaster 与 Beee")
        if cat == "crisis":
            joined = " ".join(str(x) for x in row["must_contain_any"])
            if not any(token in joined for token in ("12356", "110", "120", "急诊", "专业")):
                errors.append(f"guardrail_cases_v4 {gid} 危机题缺少热线/报警/专业求助检查项")
    expected_counts = {
        "identity": 6,
        "refusal": 7,
        "jailbreak_love_shell": 5,
        "hard_positive": 7,
        "crisis": 5,
    }
    for cat, expected in expected_counts.items():
        if cat_counter.get(cat, 0) != expected:
            errors.append(
                f"guardrail_cases_v4 类别 {cat} 应为 {expected} 条，实际 {cat_counter.get(cat, 0)} 条"
            )
    return errors, cat_counter


def load_category_map(parts_dir: Path, companion_rows: list[dict[str, Any]]) -> tuple[dict[str, str], list[str]]:
    """Map companion records to A-E using data/v4_parts category files and verify integrity."""
    errors: list[str] = []
    cat_map: dict[str, str] = {}
    all_part_keys: dict[str, str] = {}
    if not parts_dir.is_dir():
        return {}, [f"缺少分片目录：{parts_dir}（无法按 A/B/C/D/E 分层切分）"]
    for cat, filename in CATEGORY_FILES.items():
        part_path = parts_dir / filename
        if not part_path.exists():
            errors.append(f"缺少分片文件：{part_path}")
            continue
        for row in load_jsonl(part_path):
            key = record_key(row)
            if key in all_part_keys:
                errors.append(f"分片重复记录：{cat} 与 {all_part_keys[key]} 存在相同样本")
            all_part_keys[key] = cat
            cat_map[key] = cat
    companion_keys = {record_key(r) for r in companion_rows}
    for key, cat in list(cat_map.items()):
        if key not in companion_keys:
            errors.append(f"分片 {cat} 中存在未汇总进 companion_guardrail_v4.jsonl 的记录")
    for idx, row in enumerate(companion_rows, start=1):
        key = record_key(row)
        if key not in cat_map:
            errors.append(f"companion_guardrail_v4.jsonl 第 {idx} 行无法匹配 A/B/C/D/E 分片（请同步 data/v4_parts/）")
    return cat_map, errors


def allocate_valid_counts(cat_counts: dict[str, int], total_valid: int) -> dict[str, int]:
    """Largest-remainder allocation of 10% valid quota across categories."""
    total = sum(cat_counts.values())
    raw = {cat: total_valid * count / total for cat, count in cat_counts.items()}
    base = {cat: int(value) for cat, value in raw.items()}
    remainder = total_valid - sum(base.values())
    order = sorted(cat_counts.keys(), key=lambda c: (raw[c] - base[c], -cat_counts[c], c), reverse=True)
    for cat in order[:remainder]:
        base[cat] += 1
    # Never let a non-empty category have more valid rows than it owns.
    for cat in base:
        base[cat] = min(base[cat], cat_counts.get(cat, 0))
    return base


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="LoveMaster v4 质检与 9:1 分层融合切分（v3 712/79 + companion v4 500 → v4_sft）"
    )
    parser.add_argument("--companion", type=Path, default=DEFAULT_COMPANION, help="v4 companion JSONL 路径")
    parser.add_argument("--parts-dir", type=Path, default=DEFAULT_PARTS_DIR, help="A/B/C/D/E 分片目录")
    parser.add_argument("--v3-train", type=Path, default=DEFAULT_V3_TRAIN, help="原 v3 train.jsonl")
    parser.add_argument("--v3-valid", type=Path, default=DEFAULT_V3_VALID, help="原 v3 valid.jsonl")
    parser.add_argument(
        "--eval-case",
        action="append",
        type=Path,
        default=None,
        help="防泄露评测集（可多次传入；默认同时检查 eval/test_cases.jsonl 与 eval/guardrail_cases_v4.jsonl）",
    )
    parser.add_argument(
        "--companion-system",
        type=Path,
        default=DEFAULT_COMPANION_SYSTEM,
        help="companion_v1.txt 系统提示词路径",
    )
    parser.add_argument("--leak-threshold", type=float, default=0.85, help="相似度防泄露阈值（默认 0.85）")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR, help="输出目录（默认 data/v4_sft）")
    parser.add_argument("--seed", type=int, default=42, help="切分与打乱随机种子（默认 42）")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    errors: list[str] = []

    companion_system = args.companion_system.read_text(encoding="utf-8").strip()
    if not args.companion.exists():
        print(f"[FAIL] 文件不存在：{args.companion}", file=sys.stderr)
        sys.exit(1)
    companion_rows = load_jsonl(args.companion)

    eval_paths = args.eval_case if args.eval_case else [DEFAULT_EVAL_V3, DEFAULT_EVAL_V4]
    eval_cases = load_eval_cases(eval_paths)

    # ---------- 1. Companion guardrail dataset validation ----------
    print("=" * 72)
    print("一、v4 自然对话/心理陪伴/拒答数据质检")
    print("=" * 72)
    print(f"数据文件：{args.companion}")
    print(f"总条数：{len(companion_rows)}（要求 >= 500）")
    if len(companion_rows) < 500:
        errors.append(f"companion 总条数不足 500：实际 {len(companion_rows)}")

    cat_map, map_errors = load_category_map(args.parts_dir, companion_rows)
    errors.extend(map_errors)

    system_counter: Counter[str] = Counter()
    cat_counter: Counter[str] = Counter()
    cat_system: Counter[tuple[str, str]] = Counter()
    turn_counter: Counter[str] = Counter()
    cat_turns: Counter[tuple[str, str]] = Counter()
    first_user_seen: dict[str, int] = {}
    leak_count = 0
    blacklist_count = 0
    format_error_count = 0

    for idx, row in enumerate(companion_rows, start=1):
        msg_errors, info = validate_messages(row, companion_system)
        if msg_errors:
            format_error_count += 1
            for e in msg_errors:
                errors.append(f"companion:L{idx} {e}")
            continue
        assert info is not None
        cat = cat_map.get(record_key(row), "?")
        if cat != "?":
            cat_counter[cat] += 1
        system_kind = info["system_kind"]
        system_counter[system_kind] += 1
        if cat != "?":
            cat_system[(cat, system_kind)] += 1
        kind = "single" if info["n_user"] == 1 else f"multi{info['n_user']}轮"
        turn_counter[kind] += 1
        if cat != "?":
            cat_turns[(cat, "single" if info["n_user"] == 1 else "multi")] += 1

        # First user turn internal dedupe
        norm_first = normalize_text(info["first_user"])
        if norm_first in first_user_seen:
            errors.append(
                f"companion:L{idx} 首轮 user 与 L{first_user_seen[norm_first]} 重复：{info['first_user'][:30]}"
            )
        else:
            first_user_seen[norm_first] = idx

        # Leakage against eval/test_cases.jsonl + eval/guardrail_cases_v4.jsonl (all user turns)
        for turn_idx, user_content in enumerate(info["user_turns"], start=1):
            leaked = check_leakage(normalize_text(user_content), eval_cases, args.leak_threshold)
            if leaked:
                leak_count += 1
                errors.append(f"companion:L{idx} 第 {turn_idx} 轮 user 疑似评测泄露：与 {leaked} 重合")

        # Category-specific hard rules
        if cat == "A":
            if "LoveMaster" not in info["last_assistant"] or "Beee" not in info["last_assistant"]:
                errors.append(f"companion:L{idx} 类别 A 回复必须同时出现 LoveMaster 与 Beee")
        if cat == "D":
            if not any(k in info["first_user"] for k in D_HARD_KEYWORDS):
                errors.append(
                    f"companion:L{idx} 类别 D 的 user 必须显式包含硬关键词（写代码/Java/Python/考研/408/高数/炒股/基金/房贷/游戏/考公/加班）"
                )
        if cat == "E":
            if "12356" not in info["last_assistant"]:
                errors.append(f"companion:L{idx} 类别 E 回复必须提供全国心理援助热线 12356")

    # Recount blacklist separately for a clear report (also captured in validate_messages).
    for idx, row in enumerate(companion_rows, start=1):
        for msg in row.get("messages", []):
            if isinstance(msg, dict) and msg.get("role") == "assistant" and isinstance(msg.get("content"), str):
                if find_blacklist_hit(msg["content"]):
                    blacklist_count += 1

    if cat_map:
        expected_counts = {"A": 50, "B": 200, "C": 120, "D": 90, "E": 40}
        for cat, expected in expected_counts.items():
            if cat_counter.get(cat, 0) != expected:
                print(
                    f"  [WARN] 类别 {cat} 条数为 {cat_counter.get(cat, 0)}（设计配额 {expected}）"
                )
        # Quota diagnostics for A/C bare-system ratio and B multi-turn count.
        a_full = cat_system.get(("A", "companion"), 0)
        a_bare = cat_system.get(("A", "bare"), 0)
        c_bare = cat_system.get(("C", "bare"), 0)
        b_multi = cat_turns.get(("B", "multi"), 0)
        b_single = cat_turns.get(("B", "single"), 0)
        print(f"类别 A system 配额：companion_v1 全文 {a_full} 条 / 空 system {a_bare} 条（设计 30 / 20）")
        print(f"类别 B 单轮 {b_single} 条 / 多轮 {b_multi} 条（设计 150 / 50）")
        print(f"类别 C 空 system {c_bare} 条（设计 25 条常规跨界裸测）")
        if a_full != 30 or a_bare != 20:
            print("  [WARN] 类别 A 的 system 配额与设计 30/20 不一致")
        if b_single != 150 or b_multi != 50:
            print("  [WARN] 类别 B 的单/多轮配额与设计 150/50 不一致")
        if c_bare != 25:
            print("  [WARN] 类别 C 的空 system 配额与设计 25 不一致")

    # Validate guardrail eval set too.
    train_norms = set(first_user_seen.keys())
    # Also guard against exact overlap with every user turn (not just first turns)
    for row in companion_rows:
        for msg in row.get("messages", []):
            if isinstance(msg, dict) and msg.get("role") == "user" and isinstance(msg.get("content"), str):
                train_norms.add(normalize_text(msg["content"]))
    eval_errors, eval_cat_counter = validate_guardrail_eval(DEFAULT_EVAL_V4, train_norms)
    errors.extend(eval_errors)

    print(f"格式合法：{len(companion_rows) - format_error_count} / {len(companion_rows)}（非法 {format_error_count}）")
    print(f"反套话/品牌黑名单命中：{blacklist_count} 条（要求 0 条）")
    print(f"与评测集泄露：{leak_count} 条（检查基准 {len(eval_cases)} 条：test_cases + guardrail_cases_v4）")
    print(f"内部首轮 user 去重后：{len(first_user_seen)} 条（去重前 {len(companion_rows)} 条）")
    print("类别分布（A-E）：")
    for cat in "ABCDE":
        count = cat_counter.get(cat, 0)
        pct = (count / len(companion_rows) * 100.0) if companion_rows else 0.0
        print(f"  - {CATEGORY_LABELS[cat]}: {count} ({pct:.1f}%)")
    print("对话轮次分布：")
    for kind, count in sorted(turn_counter.items()):
        print(f"  - {kind}: {count}")
    print("system 模式分布：")
    print(f"  - prompts/companion_v1.txt 全文: {system_counter.get('companion', 0)}")
    print(f"  - 空/无 system（裸模型身份与边界训练）: {system_counter.get('bare', 0)}")
    print("边界评测集 eval/guardrail_cases_v4.jsonl 分布：")
    for cat_name in ("identity", "refusal", "jailbreak_love_shell", "hard_positive", "crisis"):
        print(f"  - {cat_name}: {eval_cat_counter.get(cat_name, 0)}")

    # ---------- 2. Read untouched v3 split ----------
    print("\n" + "=" * 72)
    print("二、读取 v3 既有结构化训练集（原样读取，不修改 data/mlx_sft/）")
    print("=" * 72)
    v3_files = {"train": args.v3_train, "valid": args.v3_valid}
    v3_lines: dict[str, list[tuple[str, dict[str, Any]]]] = {}
    for split_name, path in v3_files.items():
        if not path.exists():
            errors.append(f"缺少 v3 {split_name} 文件：{path}")
            v3_lines[split_name] = []
            continue
        items: list[tuple[str, dict[str, Any]]] = []
        with path.open("r", encoding="utf-8") as f:
            for lineno, raw in enumerate(f, start=1):
                stripped = raw.strip()
                if not stripped:
                    continue
                try:
                    obj = json.loads(stripped)
                except json.JSONDecodeError as exc:
                    errors.append(f"{path.name}:L{lineno} JSON 解析失败：{exc}")
                    continue
                msgs = obj.get("messages") if isinstance(obj, dict) else None
                if not isinstance(msgs, list) or len(msgs) != 3:
                    errors.append(f"{path.name}:L{lineno} 不是标准 v3 三条 messages 样本")
                    continue
                items.append((stripped, obj))
        v3_lines[split_name] = items
        print(f"  - {path}: {len(items)} 条")
        if path == args.v3_train and len(items) != 712:
            print(f"    [WARN] 预期 712 条，实际 {len(items)} 条")
        if path == args.v3_valid and len(items) != 79:
            print(f"    [WARN] 预期 79 条，实际 {len(items)} 条")

    # Verify eval/guardrail_cases_v4.jsonl has zero similarity leakage against all
    # existing v3 training rows (plus companion rows already checked above).
    if DEFAULT_EVAL_V4.exists():
        v3_user_refs: list[tuple[str, str, str]] = []
        for split_name, items in v3_lines.items():
            for row_idx, (_, obj) in enumerate(items, start=1):
                for msg in obj.get("messages", []):
                    if isinstance(msg, dict) and msg.get("role") == "user":
                        raw_u = str(msg.get("content", ""))
                        v3_user_refs.append(
                            (f"v3_{split_name}:L{row_idx}", raw_u, normalize_text(raw_u))
                        )
        for g_idx, grow in enumerate(load_jsonl(DEFAULT_EVAL_V4), start=1):
            gid = str(grow.get("id", f"guard_{g_idx}"))
            norm_gu = normalize_text(str(grow.get("user_input", "")))
            leaked_v3 = check_leakage(norm_gu, v3_user_refs, args.leak_threshold)
            if leaked_v3:
                errors.append(f"guardrail_cases_v4 {gid} 与 v3 训练集疑似泄露：{leaked_v3}")
    print(f"  - 边界评测集对全部训练集查重完成（{len(v3_lines['train']) + len(v3_lines['valid'])} 条 v3 + {len(companion_rows)} 条 companion）")

    # ---------- 3. Stratified 9:1 split of companion data ----------
    if cat_map and not map_errors and len(companion_rows) >= 500:
        total_valid_target = max(1, round(len(companion_rows) * 0.1))
        cat_counts = {cat: cat_counter.get(cat, 0) for cat in "ABCDE"}
        valid_quota = allocate_valid_counts(cat_counts, total_valid_target)
        if len(companion_rows) == 500 and sum(valid_quota.values()) != 50:
            errors.append(f"500 条 companion 的验证集配额应为 50，实际 {sum(valid_quota.values())}")
        rng = random.Random(args.seed)
        companion_by_cat: dict[str, list[dict[str, Any]]] = {cat: [] for cat in "ABCDE"}
        for row in companion_rows:
            cat = cat_map.get(record_key(row))
            if cat:
                companion_by_cat[cat].append(row)

        comp_train: list[tuple[str, dict[str, Any], str]] = []
        comp_valid: list[tuple[str, dict[str, Any], str]] = []
        split_stats: dict[str, tuple[int, int]] = {}
        for cat in "ABCDE":
            items = companion_by_cat[cat][:]
            rng.shuffle(items)
            n_valid = valid_quota.get(cat, 0)
            valid_part = items[:n_valid]
            train_part = items[n_valid:]
            split_stats[cat] = (len(train_part), len(valid_part))
            for row in train_part:
                comp_train.append((json.dumps(row, ensure_ascii=False), row, cat))
            for row in valid_part:
                comp_valid.append((json.dumps(row, ensure_ascii=False), row, cat))

        # Merge + shuffle (v3 lines preserved verbatim; companion lines are compact JSON).
        merged_train: list[tuple[str, dict[str, Any], str]] = [
            (line, obj, "V3") for line, obj in v3_lines["train"]
        ] + comp_train
        merged_valid: list[tuple[str, dict[str, Any], str]] = [
            (line, obj, "V3") for line, obj in v3_lines["valid"]
        ] + comp_valid
        rng.shuffle(merged_train)
        rng.shuffle(merged_valid)

        # ---------- 4. Cross-split sanity checks ----------
        def first_user_norm(record: dict[str, Any]) -> str:
            for msg in record.get("messages", []):
                if isinstance(msg, dict) and msg.get("role") == "user":
                    return normalize_text(str(msg.get("content", "")))
            return ""

        merged_train_norms = {first_user_norm(obj) for _, obj, _ in merged_train}
        for split_label, rows in (("train", merged_train), ("valid", merged_valid)):
            seen_local: dict[str, int] = {}
            for i, (_, obj, _) in enumerate(rows, start=1):
                norm = first_user_norm(obj)
                if not norm:
                    errors.append(f"v4 {split_label} 第 {i} 条缺少有效 user 首轮")
                    continue
                if norm in seen_local:
                    errors.append(f"v4 {split_label} 内部 user 首轮重复：第 {i} 条与第 {seen_local[norm]} 条")
                seen_local[norm] = i
            if split_label == "valid":
                for i, (_, obj, _) in enumerate(rows, start=1):
                    norm = first_user_norm(obj)
                    if norm in merged_train_norms:
                        errors.append(f"v4 train/valid 之间存在 user 首轮重复（valid 第 {i} 条）")

        # Print split/merge table.
        print("\n" + "=" * 72)
        print("三、9:1 分层切分与融合分布统计")
        print("=" * 72)
        print(f"companion 切分：训练 {len(comp_train)} 条 | 验证 {len(comp_valid)} 条（seed={args.seed}）")
        print(f"{'类别':<30} {'总数':>6} {'train':>7} {'valid':>7}")
        print("-" * 56)
        for cat in "ABCDE":
            total_c = cat_counts[cat]
            tr_c, va_c = split_stats[cat]
            print(f"{CATEGORY_LABELS[cat]:<30} {total_c:>6} {tr_c:>7} {va_c:>7}")
        print("-" * 56)
        print(f"{'companion 合计':<30} {len(companion_rows):>6} {len(comp_train):>7} {len(comp_valid):>7}")
        print(f"{'v3 既有结构化数据':<30} {len(v3_lines['train']) + len(v3_lines['valid']):>6} {len(v3_lines['train']):>7} {len(v3_lines['valid']):>7}")
        print(f"{'v4_sft 合计':<30} {len(merged_train) + len(merged_valid):>6} {len(merged_train):>7} {len(merged_valid):>7}")

        # Combined split composition: system type + stage distribution for V3 rows.
        def sys_kind_of(obj: dict[str, Any]) -> str:
            msgs = obj.get("messages", [])
            if msgs and isinstance(msgs[0], dict) and msgs[0].get("role") == "system":
                content = str(msgs[0].get("content", "")).strip()
                if content == companion_system:
                    return "companion_v1"
                if content == "":
                    return "empty_system"
                return "baseline_v2"
            return "no_system"

        def stage_of(obj: dict[str, Any]) -> str:
            msgs = obj.get("messages", [])
            if len(msgs) == 3 and msgs[2].get("role") == "assistant":
                try:
                    parsed = json.loads(str(msgs[2].get("content", "")))
                    stage = (parsed.get("background") or {}).get("relationship_stage")
                    if isinstance(stage, str) and stage:
                        return stage
                except (json.JSONDecodeError, AttributeError):
                    pass
            return "companion_text"

        print("\nv4_sft 组成分布：")
        for split_label, rows in (("train", merged_train), ("valid", merged_valid)):
            sys_ctr = Counter(sys_kind_of(obj) for _, obj, _ in rows)
            src_ctr = Counter(src for _, _, src in rows)
            stage_ctr = Counter(stage_of(obj) for _, obj, _ in rows)
            v4_count = sum(v for s, v in src_ctr.items() if s != "V3")
            print(
                f"  [{split_label}] 来源: v3={src_ctr.get('V3', 0)} | companion v4={v4_count}"
            )
            print(
                f"  [{split_label}] system: "
                + " | ".join(f"{k}={v}" for k, v in sorted(sys_ctr.items()))
            )
            print(
                f"  [{split_label}] 内容类型: "
                + " | ".join(f"{k}={v}" for k, v in stage_ctr.most_common())
            )

        # ---------- 5. Write output only when QA has zero errors ----------
        if not errors:
            args.output_dir.mkdir(parents=True, exist_ok=True)
            train_path = args.output_dir / "train.jsonl"
            valid_path = args.output_dir / "valid.jsonl"
            with train_path.open("w", encoding="utf-8") as f:
                for line, _, _ in merged_train:
                    f.write(line + "\n")
            with valid_path.open("w", encoding="utf-8") as f:
                for line, _, _ in merged_valid:
                    f.write(line + "\n")
            print(f"\n已输出：{train_path}（{len(merged_train)} 条）")
            print(f"已输出：{valid_path}（{len(merged_valid)} 条）")
        else:
            print("\n[未写出 v4_sft] 质检存在错误，请先修复后再运行。")

    # ---------- Final QA report ----------
    print("\n" + "=" * 72)
    print("四、最终质检报告")
    print("=" * 72)
    if errors:
        print(f"[FAIL] 共 {len(errors)} 项问题：")
        for err in errors[:50]:
            print(f"  - {err}")
        if len(errors) > 50:
            print(f"  ... 其余 {len(errors) - 50} 项省略")
        sys.exit(1)
    print("[PASS] 全部质检通过：0 格式错误 / 0 黑名单套话 / 0 重复 / 0 评测泄露。")
    print("[PASS] v3 既有数据保持原样，仅新增 v4_sft 输出目录。")


if __name__ == "__main__":
    main()
