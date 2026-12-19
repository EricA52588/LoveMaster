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
    ("复合", ["复合", "重新在一起", "挽回", "和好", "回头找", "前任", "前男友", "前女友"]),
    (
        "冷战",
        [
            "冷战", "冷暴力", "不回消息", "已读不回", "不理我", "几天没联系", "不说话", "躲着我",
            "冷淡", "冷落", "疏远", "爱答不理", "不联系", "不接电话", "敷衍", "沉默", "回避",
            "赌气", "不搭理", "没回", "不回我",
        ],
    ),
    (
        "现实冲突",
        [
            "彩礼", "买房", "房子", "父母反对", "不同意", "异地", "婆媳", "订婚", "结婚",
            "工资卡", "经济", "催婚", "家庭条件", "房产", "借钱", "存款",
        ],
    ),
    ("分手", ["分手", "提分", "拉黑", "失恋", "被甩", "分开", "离婚", "出轨", "背叛", "劈腿", "移情别恋"]),
    ("暧昧", ["暧昧", "暗恋", "表白", "相亲", "追求", "备胎", "喜欢一个", "认识不久", "聊了", "好感", "约会", "单恋", "心动"]),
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


def load_excluded(exclude_path: Path | None) -> tuple[set[str], Counter[str]]:
    """Load already-used normalized inputs and (if distilled messages JSONL) their real stage counts."""
    excluded: set[str] = set()
    stage_counts: Counter[str] = Counter()
    if not exclude_path or not exclude_path.exists():
        return excluded, stage_counts

    with exclude_path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(obj, dict):
                continue

            if isinstance(obj.get("messages"), list) and len(obj["messages"]) >= 2:
                user_text = str(obj["messages"][1].get("content", "")).strip()
                if user_text:
                    excluded.add(normalize_text(user_text))
                if len(obj["messages"]) >= 3:
                    try:
                        asst = json.loads(str(obj["messages"][2].get("content", "")))
                        stage = (asst.get("background") or {}).get("relationship_stage")
                        if isinstance(stage, str) and stage:
                            stage_counts[stage] += 1
                    except json.JSONDecodeError:
                        pass
            elif isinstance(obj.get("user_input"), str) and obj["user_input"].strip():
                excluded.add(normalize_text(obj["user_input"]))
                bucket = obj.get("bucket")
                if isinstance(bucket, str) and bucket:
                    stage_counts[bucket] += 1
    return excluded, stage_counts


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
    parser.add_argument(
        "--exclude",
        type=Path,
        default=None,
        help="已有样本文件路径（如 data/distilled.jsonl），跳过已存在输入并按缺口均衡补齐配额",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    if not args.input.exists():
        print(f"[错误] 原始数据文件不存在：{args.input}", file=sys.stderr)
        sys.exit(1)

    raw_data = json.loads(args.input.read_text(encoding="utf-8"))
    eval_cases = load_eval_inputs(args.eval_cases)
    excluded_norm, existing_stages = load_excluded(args.exclude)

    tag_counter: Counter[str] = Counter()
    buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
    seen_norm: set[str] = set(excluded_norm)
    leaked_skipped = 0
    excluded_skipped = 0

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
            if norm in excluded_norm:
                excluded_skipped += 1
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

    print(
        f"原始总条数：{len(raw_data)} | `{args.tag}` 标签条数：{tag_counter[args.tag]} | "
        f"跳过已有：{excluded_skipped} | 过滤泄露：{leaked_skipped}"
    )
    print("清洗后可用候选池分布：")
    for b, _ in STAGE_BUCKETS:
        print(f"  - {b}: {len(buckets[b])} 条")

    # Stratified balanced sampling across the 6 stage buckets (compensating for existing_stages)
    rng = random.Random(args.seed)
    for b in buckets:
        rng.shuffle(buckets[b])

    bucket_names = [b for b, _ in STAGE_BUCKETS]
    selected: list[dict[str, Any]] = []
    existing_in_buckets = sum(existing_stages.get(b, 0) for b in bucket_names)
    combined_target = args.total + existing_in_buckets
    target_per_bucket = max(1, (combined_target + len(bucket_names) - 1) // len(bucket_names))

    # First pass: allocate each bucket up to its deficit quota (target_per_bucket - existing)
    leftovers: dict[str, list[dict[str, Any]]] = {}
    for b in bucket_names:
        pool = buckets[b]
        quota = max(0, target_per_bucket - existing_stages.get(b, 0))
        take = min(len(pool), quota)
        selected.extend(pool[:take])
        leftovers[b] = pool[take:]

    # Trim if rounding pushed selected slightly over args.total
    if len(selected) > args.total:
        rng.shuffle(selected)
        selected = selected[: args.total]

    # Second pass: round-robin top up from remaining pools so no single bucket dominates
    while len(selected) < args.total:
        progressed = False
        for b in bucket_names:
            if leftovers[b] and len(selected) < args.total:
                selected.append(leftovers[b].pop())
                progressed = True
        if not progressed:
            break

    rng.shuffle(selected)

    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("w", encoding="utf-8") as f:
        for row in selected:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    final_dist = Counter(r["bucket"] for r in selected)
    print(f"\n已导出 {len(selected)} 条均衡样本至：{args.output}")
    for b in bucket_names:
        ext = existing_stages.get(b, 0)
        suffix = f"（已有 {ext} + 新增 {final_dist[b]} = 预计 {ext + final_dist[b]}）" if ext else ""
        print(f"  - {b}: {final_dist[b]} 条{suffix}")


if __name__ == "__main__":
    main()
