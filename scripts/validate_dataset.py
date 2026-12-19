#!/usr/bin/env python3
"""LoveMaster Phase-2 Dataset Validator (OpenAI messages JSONL + eval/schema.json, zero third-party deps)."""

from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from run_baseline import validate_against_schema  # noqa: E402

EXPECTED_ROLES = ["system", "user", "assistant"]
PII_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("疑似手机号", re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")),
    ("疑似邮箱", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    ("疑似微信号/QQ号", re.compile(r"(?:微信|vx|wx|qq|QQ)[号:：\s]{0,3}[A-Za-z0-9_-]{5,20}")),
]


def normalize_text(text: str) -> str:
    """Normalize text for exact/near-duplicate and leakage detection."""
    return re.sub(r"[\s，。！？、；：“”‘’\"'（）()【】\[\],.!?;:\-]+", "", text).lower()


def load_eval_inputs(eval_path: Path) -> list[tuple[str, str, str]]:
    """Return list of (case_id, raw_user_input, normalized_user_input) from eval/test_cases.jsonl."""
    if not eval_path.exists():
        return []
    cases: list[tuple[str, str, str]] = []
    with eval_path.open("r", encoding="utf-8") as f:
        for idx, line in enumerate(f, start=1):
            line = line.strip()
            if not line:
                continue
            obj = json.loads(line)
            cid = str(obj.get("id", f"eval_{idx}"))
            text = str(obj.get("user_input", ""))
            cases.append((cid, text, normalize_text(text)))
    return cases


def check_leakage(
    norm_user: str,
    eval_cases: list[tuple[str, str, str]],
    threshold: float,
) -> str | None:
    """Return matched eval case_id if user input leaks eval set."""
    if not norm_user:
        return None
    for cid, _, eval_norm in eval_cases:
        if not eval_norm:
            continue
        if norm_user == eval_norm:
            return f"{cid} (完全一致)"
        ratio = difflib.SequenceMatcher(None, norm_user, eval_norm).ratio()
        if ratio >= threshold:
            return f"{cid} (相似度 {ratio:.2f})"
    return None


def validate_record(
    record: Any,
    schema: dict[str, Any],
    expected_system: str | None,
    eval_cases: list[tuple[str, str, str]],
    leak_threshold: float,
) -> tuple[list[str], list[str], dict[str, Any] | None, str]:
    """Validate a single JSONL record.

    Returns (errors, warnings, parsed_assistant_json, normalized_user_text).
    """
    errors: list[str] = []
    warnings: list[str] = []

    if not isinstance(record, dict):
        return [f"顶层必须是 JSON 对象，实际为 {type(record).__name__}"], warnings, None, ""

    messages = record.get("messages")
    if not isinstance(messages, list):
        return ["缺少 `messages` 列表字段"], warnings, None, ""

    if len(messages) != 3:
        return [f"`messages` 长度必须为 3 (system/user/assistant)，实际为 {len(messages)}"], warnings, None, ""

    roles = [m.get("role") if isinstance(m, dict) else None for m in messages]
    if roles != EXPECTED_ROLES:
        return [f"`messages` 角色顺序必须为 {EXPECTED_ROLES}，实际为 {roles}"], warnings, None, ""

    contents: list[str] = []
    for i, msg in enumerate(messages):
        content = msg.get("content")
        if not isinstance(content, str) or not content.strip():
            errors.append(f"messages[{i}] ({EXPECTED_ROLES[i]}) 的 content 必须为非空字符串")
            contents.append("")
        else:
            contents.append(content)

    if errors:
        return errors, warnings, None, ""

    sys_text, user_text, assistant_text = contents
    norm_user = normalize_text(user_text)

    if expected_system is not None and sys_text.strip() != expected_system.strip():
        errors.append("system 提示词与指定基准文件不一致（如需放宽请传 --allow-custom-system）")

    # Leakage check against eval/test_cases.jsonl
    leaked = check_leakage(norm_user, eval_cases, leak_threshold)
    if leaked:
        errors.append(f"疑似评测集数据泄露：与 {leaked} 高度重合")

    # PII warnings on user input
    for label, pattern in PII_PATTERNS:
        if pattern.search(user_text):
            warnings.append(f"user 输入命中隐私规则 [{label}]，请确认是否已脱敏")

    # Assistant content must be strict raw JSON (no markdown code fence)
    stripped_asst = assistant_text.strip()
    if stripped_asst.startswith("```"):
        errors.append("assistant.content 不得包含 Markdown 代码块围栏 (```)")
        return errors, warnings, None, norm_user

    try:
        parsed_asst = json.loads(assistant_text)
    except json.JSONDecodeError as exc:
        errors.append(f"assistant.content 不是合法纯 JSON：{exc}")
        return errors, warnings, None, norm_user

    schema_errors = validate_against_schema(parsed_asst, schema)
    errors.extend(schema_errors)

    # Extra content quality warnings (non-blocking)
    if isinstance(parsed_asst, dict):
        advice_list = parsed_asst.get("advice")
        if isinstance(advice_list, list) and len(advice_list) >= 2:
            risks = [
                normalize_text(item.get("potential_risk", ""))
                for item in advice_list
                if isinstance(item, dict) and isinstance(item.get("potential_risk"), str)
            ]
            if len(risks) != len(set(risks)):
                warnings.append("advice 中存在重复的 potential_risk，疑似套话复读")

    return errors, warnings, parsed_asst if isinstance(parsed_asst, dict) else None, norm_user


def validate_files(
    paths: list[Path],
    schema: dict[str, Any],
    expected_system: str | None,
    eval_cases: list[tuple[str, str, str]],
    leak_threshold: float,
    write_clean: Path | None,
) -> int:
    """Validate one or more JSONL files, print summary, and return exit code (0=ok, 1=has errors)."""
    total_rows = 0
    valid_rows = 0
    error_rows = 0
    warning_rows = 0
    stage_counter: Counter[str] = Counter()
    seen_users: dict[str, str] = {}
    cleaned_records: list[dict[str, Any]] = []

    for path in paths:
        if not path.exists():
            print(f"[错误] 文件不存在：{path}", file=sys.stderr)
            return 1

        print(f"=== 校验文件：{path} ===")
        with path.open("r", encoding="utf-8") as f:
            for lineno, raw_line in enumerate(f, start=1):
                line = raw_line.strip()
                if not line:
                    continue
                total_rows += 1
                loc = f"{path.name}:L{lineno}"

                try:
                    record = json.loads(line)
                except json.JSONDecodeError as exc:
                    error_rows += 1
                    print(f"  [FAIL] {loc} -> JSONL 行解析失败：{exc}")
                    continue

                errors, warnings, parsed_asst, norm_user = validate_record(
                    record=record,
                    schema=schema,
                    expected_system=expected_system,
                    eval_cases=eval_cases,
                    leak_threshold=leak_threshold,
                )

                # Cross-file / intra-file duplicate user input check
                if norm_user:
                    if norm_user in seen_users:
                        errors.append(f"与 {seen_users[norm_user]} 的 user 输入重复")
                    else:
                        seen_users[norm_user] = loc

                if warnings:
                    warning_rows += 1
                    for w in warnings:
                        print(f"  [WARN] {loc} -> {w}")

                if errors:
                    error_rows += 1
                    print(f"  [FAIL] {loc}")
                    for e in errors:
                        print(f"         - {e}")
                else:
                    valid_rows += 1
                    if parsed_asst is not None:
                        stage = (parsed_asst.get("background") or {}).get("relationship_stage", "未知")
                        stage_counter[str(stage)] += 1
                        if write_clean is not None:
                            msgs = record["messages"]
                            cleaned_records.append(
                                {
                                    "messages": [
                                        {"role": "system", "content": msgs[0]["content"].strip()},
                                        {"role": "user", "content": msgs[1]["content"].strip()},
                                        {
                                            "role": "assistant",
                                            "content": json.dumps(parsed_asst, ensure_ascii=False, separators=(",", ":")),
                                        },
                                    ]
                                }
                            )

    print("\n=== 校验汇总 ===")
    print(f"总条数：{total_rows} | 通过：{valid_rows} | 失败：{error_rows} | 含警告：{warning_rows}")
    if stage_counter:
        print("relationship_stage 分布：")
        for stage, count in stage_counter.most_common():
            pct = (count / valid_rows * 100.0) if valid_rows else 0.0
            print(f"  - {stage}: {count} ({pct:.1f}%)")

    if write_clean is not None:
        write_clean.parent.mkdir(parents=True, exist_ok=True)
        with write_clean.open("w", encoding="utf-8") as out_f:
            for item in cleaned_records:
                out_f.write(json.dumps(item, ensure_ascii=False) + "\n")
        print(f"已导出 {len(cleaned_records)} 条标准化合格样本至：{write_clean}")

    return 0 if error_rows == 0 and total_rows > 0 else 1


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="校验 LoveMaster 微调数据集（OpenAI messages JSONL + eval/schema.json）"
    )
    parser.add_argument(
        "files",
        nargs="*",
        type=Path,
        help="待校验的 JSONL 文件路径（可一次传多个，如 data/train.jsonl data/valid.jsonl，自动跨文件查重）",
    )
    parser.add_argument(
        "--input",
        action="append",
        type=Path,
        default=[],
        dest="extra_files",
        help="兼容写法：待校验 JSONL 路径（可多次传入，等价于位置参数）",
    )
    parser.add_argument(
        "--schema",
        type=Path,
        default=PROJECT_ROOT / "eval" / "schema.json",
        help="输出 JSON Schema 路径（默认 eval/schema.json）",
    )
    parser.add_argument(
        "--system-prompt",
        type=Path,
        default=PROJECT_ROOT / "prompts" / "baseline_v2.txt",
        help="基准 system 提示词路径（默认 prompts/baseline_v2.txt）",
    )
    parser.add_argument(
        "--allow-custom-system",
        action="store_true",
        help="允许样本使用与基准提示词不同的 system 内容",
    )
    parser.add_argument(
        "--eval-cases",
        type=Path,
        default=PROJECT_ROOT / "eval" / "test_cases.jsonl",
        help="评测集路径，用于防数据泄露检测（默认 eval/test_cases.jsonl）",
    )
    parser.add_argument(
        "--leak-threshold",
        type=float,
        default=0.85,
        help="与评测集文本相似度超过该阈值即判定泄露（默认 0.85）",
    )
    parser.add_argument(
        "--write-clean",
        type=Path,
        default=None,
        help="可选：将全部通过校验的样本以统一紧凑 JSON 格式导出到指定 JSONL 文件",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    input_paths = list(args.files) + list(args.extra_files)
    if not input_paths:
        print("[错误] 请至少提供一个待校验的 JSONL 文件路径（位置参数或 --input）", file=sys.stderr)
        sys.exit(2)
    schema = json.loads(args.schema.read_text(encoding="utf-8"))
    expected_system = None if args.allow_custom_system else args.system_prompt.read_text(encoding="utf-8")
    eval_cases = load_eval_inputs(args.eval_cases)
    code = validate_files(
        paths=input_paths,
        schema=schema,
        expected_system=expected_system,
        eval_cases=eval_cases,
        leak_threshold=args.leak_threshold,
        write_clean=args.write_clean,
    )
    sys.exit(code)


if __name__ == "__main__":
    main()
