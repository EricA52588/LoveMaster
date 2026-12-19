#!/usr/bin/env python3
"""Stratified 8:2 train/valid splitter for LoveMaster messages JSONL datasets."""

from __future__ import annotations

import argparse
import json
import random
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from lovemaster_schema import ChatSample  # noqa: E402


def get_stage(record: dict[str, Any]) -> str:
    try:
        return ChatSample.from_messages_dict(record).analysis.background.relationship_stage
    except Exception:
        return "其他"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="按 relationship_stage 分层切分 train.jsonl / valid.jsonl")
    parser.add_argument(
        "--input",
        type=Path,
        default=PROJECT_ROOT / "data" / "distilled.jsonl",
        help="输入合格 JSONL 文件（默认 data/distilled.jsonl）",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=PROJECT_ROOT / "data" / "mlx_sft",
        help="输出目录，将写入 train.jsonl 与 valid.jsonl（默认 data/mlx_sft）",
    )
    parser.add_argument("--val-ratio", type=float, default=0.2, help="验证集比例（默认 0.2）")
    parser.add_argument("--max-per-stage", type=int, default=0, help="每个阶段最大保留条数，0 表示不限")
    parser.add_argument("--max-other", type=int, default=0, help="“其他”阶段单独上限，0 表示跟随 --max-per-stage")
    parser.add_argument("--seed", type=int, default=42, help="随机种子（默认 42）")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    rows = [json.loads(line) for line in args.input.read_text(encoding="utf-8").splitlines() if line.strip()]
    rng = random.Random(args.seed)

    by_stage: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        by_stage[get_stage(r)].append(r)

    # Optional per-stage capping to prevent majority-class dominance
    if args.max_per_stage > 0 or args.max_other > 0:
        capped_total = 0
        for stage in sorted(by_stage.keys()):
            items = by_stage[stage]
            rng.shuffle(items)
            cap = args.max_other if (stage == "其他" and args.max_other > 0) else args.max_per_stage
            if cap > 0 and len(items) > cap:
                by_stage[stage] = items[:cap]
            capped_total += len(by_stage[stage])
        total_used = capped_total
    else:
        total_used = len(rows)

    target_val = max(1, round(total_used * args.val_ratio))
    train_rows: list[dict[str, Any]] = []
    valid_rows: list[dict[str, Any]] = []

    # First pass: stratified allocation per stage
    for stage, items in sorted(by_stage.items(), key=lambda kv: -len(kv[1])):
        rng.shuffle(items)
        if len(items) <= 1:
            train_rows.extend(items)
            continue
        k = max(1, round(len(items) * args.val_ratio))
        k = min(k, len(items) - 1)  # keep at least 1 in train
        valid_rows.extend(items[:k])
        train_rows.extend(items[k:])

    # Adjust to exact target_val if rounding drifted
    rng.shuffle(valid_rows)
    rng.shuffle(train_rows)
    while len(valid_rows) > target_val:
        train_rows.append(valid_rows.pop())
    while len(valid_rows) < target_val and len(train_rows) > 1:
        valid_rows.append(train_rows.pop())

    rng.shuffle(train_rows)
    rng.shuffle(valid_rows)

    args.output_dir.mkdir(parents=True, exist_ok=True)
    train_path = args.output_dir / "train.jsonl"
    valid_path = args.output_dir / "valid.jsonl"

    train_path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in train_rows) + "\n", encoding="utf-8")
    valid_path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in valid_rows) + "\n", encoding="utf-8")

    print(f"切分完成：train={len(train_rows)} 条 -> {train_path}")
    print(f"         valid={len(valid_rows)} 条 -> {valid_path}")
    print("train 分布：", dict(Counter(get_stage(r) for r in train_rows)))
    print("valid 分布：", dict(Counter(get_stage(r) for r in valid_rows)))


if __name__ == "__main__":
    main()
