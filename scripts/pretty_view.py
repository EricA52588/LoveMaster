#!/usr/bin/env python3
"""Human-friendly pretty viewer & exporter for LoveMaster JSON/JSONL files.

Keeps machine-required single-line `.jsonl` files untouched, while unpacking nested JSON strings
(such as `messages[2].content` or `raw_output`) and optionally folding the repetitive system prompt
into clean, indented JSON for easy reading in terminal or IDE.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from lovemaster_schema import ChatSample  # noqa: E402


def try_parse_json_string(value: Any) -> Any:
    """If value is a JSON object/array string, parse it so pretty output is properly indented."""
    if not isinstance(value, str):
        return value
    stripped = value.strip()
    if not stripped or stripped[0] not in "{[":
        return value
    try:
        return json.loads(stripped)
    except json.JSONDecodeError:
        return value


def format_record(record: Any, *, show_system: bool = False) -> Any:
    """Transform a single JSONL record into a human-friendly nested object."""
    if not isinstance(record, dict):
        return record

    # Fast path for standard LoveMaster ChatSample messages JSONL
    if isinstance(record.get("messages"), list):
        try:
            sample = ChatSample.from_messages_dict(record)
            return sample.to_readable_dict(show_system=show_system)
        except Exception:
            # Fallback: format generic messages list
            formatted_msgs = []
            for m in record["messages"]:
                if not isinstance(m, dict):
                    formatted_msgs.append(m)
                    continue
                role = m.get("role", "")
                content = m.get("content", "")
                if role == "system" and not show_system and isinstance(content, str):
                    content = f"<system prompt omitted ({len(content)} chars); use --show-system to expand>"
                else:
                    content = try_parse_json_string(content)
                formatted_msgs.append({"role": role, "content": content})
            out = dict(record)
            out["messages"] = formatted_msgs
            return out

    # Generic dict (e.g., eval/test_cases.jsonl, raw_inputs.jsonl, experiments/*/results.jsonl)
    out = {}
    for k, v in record.items():
        if k in ("raw_output", "last_raw_output") and isinstance(v, str):
            out[k] = try_parse_json_string(v)
        else:
            out[k] = v
    return out


def load_records(path: Path) -> list[Any]:
    text = path.read_text(encoding="utf-8").strip()
    if not text:
        return []
    if path.suffix.lower() == ".json":
        data = json.loads(text)
        return data if isinstance(data, list) else [data]
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="把单行 JSONL 展开成带缩进换行的可读 JSON（自动解包嵌套 JSON 字符串，默认折叠重复 system 提示词）"
    )
    parser.add_argument("input", type=Path, help="输入的 .jsonl 或 .json 文件路径")
    parser.add_argument("--index", type=int, default=None, help="只查看第 N 条（从 0 开始）")
    parser.add_argument("--limit", type=int, default=0, help="最多显示前 N 条（默认 0 表示全部）")
    parser.add_argument("--show-system", action="store_true", help="展开完整的 system 提示词（默认折叠）")
    parser.add_argument("--output", type=Path, default=None, help="写入指定的可读 .json 文件")
    parser.add_argument(
        "--export",
        action="store_true",
        help="自动在同目录导出 <原文件名>.pretty.json（方便在编辑器里折叠阅读）",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    if not args.input.exists():
        print(f"[错误] 文件不存在：{args.input}", file=sys.stderr)
        sys.exit(1)

    records = load_records(args.input)
    if args.index is not None:
        if not (0 <= args.index < len(records)):
            print(f"[错误] --index {args.index} 越界（共 {len(records)} 条）", file=sys.stderr)
            sys.exit(1)
        selected = [records[args.index]]
    elif args.limit > 0:
        selected = records[: args.limit]
    else:
        selected = records

    formatted = [format_record(r, show_system=args.show_system) for r in selected]
    payload: Any = formatted[0] if args.index is not None else formatted
    pretty_text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"

    out_path = args.output
    if args.export and out_path is None:
        out_path = args.input.with_name(f"{args.input.stem}.pretty.json")

    if out_path is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(pretty_text, encoding="utf-8")
        print(f"已导出可读版（{len(formatted)} 条）：{out_path}")
    else:
        print(pretty_text, end="")


if __name__ == "__main__":
    main()
