#!/usr/bin/env python3
"""LoveMaster Phase-2 Raw Data Cleaner & Stratified Sampler (PsyDTCorpus -> data/raw_inputs.jsonl)."""

from __future__ import annotations

import argparse
import json
import random
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from validate_dataset import check_leakage, load_eval_inputs, normalize_text  # noqa: E402

# Priority-ordered buckets aligned with eval/schema.json relationship_stage
STAGE_BUCKETS: list[tuple[str, list[str]]] = [
    ("复合", ["复合", "前任", "前男友", "前女友", "重新在一起", "挽回前"]),
    ("冷战", ["冷战", "冷暴力", "不回消息", "已读不回", "不理我", "几天没联系", "不说话", "躲着我"]),
    ("现实冲突", ["彩礼", "买房", "房子", "父母反对", "不同意", "异地", "婆媳", "订婚", "结婚", "工资卡", "经济", "催婚", "家庭条件"]),
    ("分手", ["分手", "提分", "拉黑", "失恋", "被甩", "分开", "离婚", "出轨", "背叛"]),
    ("暧昧", ["暧昧", "暗恋", "表白", "相亲", "追求", "备胎", "喜欢一个", "认识不久", "聊了"]),
    ("恋爱", []),  # fallback for general relationship/marriage cases
]

GREETING_PREFIX = re.compile(
    r"^(?:(?:你好|您好|老师好|咨询师好|晚上好|早上好|下午好|嗨|哈喽)[，,。！!~\s]*)+"
)
PII_REPLACEMENTS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"), "[手机号]"),
    (re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), "[邮箱]"),
    (re.compile(r"(?:微信|vx|wx|qq|QQ)[号:：\s]{0,3}[A-Za-z0-9_-]{5,20}"), "[社交账号]"),
]


def extract_user_story(messages: list[dict[str, Any]], max_turns: int = 4) -> str:
    """Combine the opening user turns of a counseling session into one coherent self-narrative."""
    user_turns: list[str] = []
    for msg in messages:
        if not isinstance(msg, dict) or msg.get("role") != "user":
            continue
        text = str(msg.get("content", "")).strip()
        if not text:
            continue
        cleaned = GREETING_PREFIX.sub("", text).strip()
        # Skip pure greetings or ultra-short acknowledgements
        if len(cleaned) < 8:
            continue
        user_turns.append(cleaned)
        if len(user_turns) >= max_turns:
            break

    if not user_turns:
        return ""

    # Join turns cleanly without duplicated punctuation
    parts: list[str] = []
    for t in user_turns:
        t = re.sub(r"\s+", " ", t).strip()
        if t[-1] not in "。！？!?…":
            t += "。"
        parts.append(t)
    story = "".join(parts)

    for pattern, repl in PII_REPLACEMENTS:
        story = pattern.sub(repl, story)
    return story


def classify_bucket(text: str) -> str:
    """Assign a rough stage bucket by keyword priority for balanced sampling."""
    for bucket, keywords in STAGE_BUCKETS:
        if not keywords:
            return bucket
        if any(kw in text for kw in keywords):
            return bucket
    return "恋爱"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="从 PsyDTCorpus 清洗、脱敏并按关系阶段均衡抽样生成 data/raw_inputs.jsonl"
    )
    parser.add_argument(
        "--input",
        type=Path,
        default=PROJECT_ROOT / "data" / "raw" / "PsyDTCorpus_train_mulit_turn_packing.json",
        help="原始 PsyDTCorpus JSON 文件路径",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=PROJECT_ROOT / "data" / "raw_inputs.jsonl",
        help="输出路径（默认 data/raw_inputs.jsonl）",
    )
    parser.add_argument(
        "--tag",
        type=str,
        default="婚恋",
        help="保留的 normalizedTag（默认 婚恋）",
    )
    parser.add_argument("--total", type=int, default=50, help="目标抽样总条数（默认 50）")
    parser.add_argument("--max-turns", type=int, default=4, help="每条对话最多合并前几轮 user 发言（默认 4）")
    parser.add_argument("--min-len", type=int, default=60, help="合并后最小字数（默认 60）")
    parser.add_argument("--max-len", type=int, default=500, help="合并后最大字数（默认 500）")
    parser.add_argument("--seed", type=int, default=42, help="随机种子，保证可复现（默认 42）")
    parser.add_argument(
        "--eval-cases",
        type=Path,
        default=PROJECT_ROOT / "eval" / "test_cases.jsonl",
        help="评测集路径，自动剔除相似样本（默认 eval/test_cases.jsonl）",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    if not args.input.exists():
        print(f"[错误] 原始数据文件不存在：{args.input}", file=sys.stderr)
        sys.exit(1)

    raw_data = json.loads(args.input.read_text(encoding="utf-8"))
    eval_cases = load_eval_inputs(args.eval_cases)

    tag_counter: Counter[str] = Counter()
    buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
    seen_norm: set[str] = set()
    leaked_skipped = 0

    for item in raw_data:
        if not isinstance(item, dict):
            continue
        tag = str(item.get("normalizedTag", ""))
        tag_counter[tag] += 1
        if args.tag and tag != args.tag:
            continue

        story = extract_user_story(item.get("messages") or [], max_turns=args.max_turns)
        if not (args.min_len <= len(story) <= args.max_len):
            continue

        norm = normalize_text(story)
        if norm in seen_norm:
            continue
        if check_leakage(norm, eval_cases, threshold=0.80):
            leaked_skipped += 1
            continue
        seen_norm.add(norm)

        bucket = classify_bucket(story)
        buckets[bucket].append(
            {
                "id": f"psydt_{item.get('id', len(seen_norm))}",
                "source": "PsyDTCorpus",
                "bucket": bucket,
                "user_input": story,
            }
        )

    print(f"原始总条数：{len(raw_data)} | `{args.tag}` 标签条数：{tag_counter[args.tag]} | 过滤泄露：{leaked_skipped}")
    print("清洗后可用候选池分布：")
    for b, _ in STAGE_BUCKETS:
        print(f"  - {b}: {len(buckets[b])} 条")

    # Stratified balanced sampling across the 6 stage buckets
    rng = random.Random(args.seed)
    for b in buckets:
        rng.shuffle(buckets[b])

    bucket_names = [b for b, _ in STAGE_BUCKETS]
    selected: list[dict[str, Any]] = []
    per_bucket_quota = max(1, args.total // len(bucket_names))

    # First pass: take up to per_bucket_quota from each bucket
    leftovers: list[dict[str, Any]] = []
    for b in bucket_names:
        pool = buckets[b]
        take = min(len(pool), per_bucket_quota)
        selected.extend(pool[:take])
        leftovers.extend(pool[take:])

    # Second pass: top up to args.total from remaining pools
    if len(selected) < args.total and leftovers:
        rng.shuffle(leftovers)
        need = args.total - len(selected)
        selected.extend(leftovers[:need])

    rng.shuffle(selected)

    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("w", encoding="utf-8") as f:
        for row in selected:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    final_dist = Counter(r["bucket"] for r in selected)
    print(f"\n已导出 {len(selected)} 条均衡种子样本至：{args.output}")
    for b in bucket_names:
        print(f"  - {b}: {final_dist[b]} 条")


if __name__ == "__main__":
    main()
