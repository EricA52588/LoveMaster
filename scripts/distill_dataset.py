#!/usr/bin/env python3
"""LoveMaster Phase-2 Batch Distillation Script (OpenAI-compatible teacher API, zero third-party deps)."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
import sys
import time
import urllib.error
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from run_baseline import http_json_request, parse_json_output, validate_against_schema  # noqa: E402
from validate_dataset import check_leakage, load_eval_inputs, normalize_text  # noqa: E402


def load_raw_inputs(input_path: Path) -> list[tuple[str, str]]:
    """Load raw user inputs from JSONL (user_input/text/question) or plain text (1 item per line)."""
    if not input_path.exists():
        print(f"[错误] 输入文件不存在：{input_path}", file=sys.stderr)
        sys.exit(1)

    items: list[tuple[str, str]] = []
    with input_path.open("r", encoding="utf-8") as f:
        for idx, raw_line in enumerate(f, start=1):
            line = raw_line.strip()
            if not line:
                continue
            item_id = f"raw_{idx:04d}"
            text = ""
            if line.startswith("{"):
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError as exc:
                    print(f"[警告] 第 {idx} 行 JSON 解析失败，已跳过：{exc}", file=sys.stderr)
                    continue
                if isinstance(obj, dict):
                    item_id = str(obj.get("id") or item_id)
                    for key in ("user_input", "text", "question", "content", "input"):
                        val = obj.get(key)
                        if isinstance(val, str) and val.strip():
                            text = val.strip()
                            break
            else:
                text = line

            if text:
                items.append((item_id, text))
    return items


def load_completed_users(output_path: Path) -> set[str]:
    """Read already-distilled normalized user texts for resume support."""
    completed: set[str] = set()
    if not output_path.exists():
        return completed
    with output_path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
                msgs = obj.get("messages")
                if isinstance(msgs, list) and len(msgs) >= 2:
                    user_text = msgs[1].get("content", "")
                    if isinstance(user_text, str) and user_text.strip():
                        completed.add(normalize_text(user_text))
            except json.JSONDecodeError:
                continue
    return completed


def call_teacher(
    base_url: str,
    model: str,
    api_key: str,
    messages: list[dict[str, str]],
    temperature: float,
    max_tokens: int,
    timeout: int,
    json_mode: bool,
) -> str:
    """Call OpenAI-compatible /chat/completions and return assistant content."""
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": False,
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}

    resp = http_json_request(
        f"{base_url.rstrip('/')}/chat/completions",
        payload=payload,
        api_key=api_key,
        timeout=timeout,
    )
    choices = resp.get("choices") or []
    if choices and isinstance(choices[0], dict):
        return (choices[0].get("message") or {}).get("content", "") or ""
    return ""


def distill_one(
    user_text: str,
    teacher_prompt: str,
    schema: dict[str, Any],
    base_url: str,
    model: str,
    api_key: str,
    temperature: float,
    max_tokens: int,
    timeout: int,
    json_mode: bool,
    max_retries: int,
) -> tuple[dict[str, Any] | None, list[str], str]:
    """Distill a single user_text with schema-guided self-correction retries.

    Returns (parsed_json_or_none, last_errors, last_raw_output).
    """
    messages: list[dict[str, str]] = [
        {"role": "system", "content": teacher_prompt},
        {"role": "user", "content": user_text},
    ]
    last_errors: list[str] = []
    last_raw = ""

    for attempt in range(max_retries + 1):
        try:
            raw_output = call_teacher(
                base_url=base_url,
                model=model,
                api_key=api_key,
                messages=messages,
                temperature=temperature,
                max_tokens=max_tokens,
                timeout=timeout,
                json_mode=json_mode,
            )
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError) as exc:
            last_errors = [f"API 请求失败 (attempt {attempt + 1}): {exc}"]
            if attempt < max_retries:
                time.sleep(min(2 * (attempt + 1), 6))
                continue
            return None, last_errors, last_raw

        last_raw = raw_output
        parsed, _, lenient_ok, parse_error = parse_json_output(raw_output)
        if not lenient_ok or not isinstance(parsed, dict):
            last_errors = [parse_error or "输出不是合法 JSON 对象"]
        else:
            schema_errors = validate_against_schema(parsed, schema)
            if not schema_errors:
                return parsed, [], raw_output
            last_errors = schema_errors

        if attempt < max_retries:
            err_bullets = "\n".join(f"- {e}" for e in last_errors[:10])
            messages.append({"role": "assistant", "content": raw_output})
            messages.append(
                {
                    "role": "user",
                    "content": (
                        "你刚才生成的 JSON 未通过 Schema 校验，错误如下：\n"
                        f"{err_bullets}\n\n"
                        "请严格修复上述全部问题，直接输出修正后的纯 JSON 对象（严禁加 ```json 围栏或多余文字）。"
                    ),
                }
            )

    return None, last_errors, last_raw


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="批量调用教师模型 API 蒸馏 LoveMaster 结构化微调数据（自带 Schema 校验、自动修正重试与断点续传）"
    )
    parser.add_argument(
        "--input",
        type=Path,
        default=PROJECT_ROOT / "data" / "raw_inputs.jsonl",
        help="清洗后的原始输入文件（JSONL 或每行一条的 TXT，默认 data/raw_inputs.jsonl）",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=PROJECT_ROOT / "data" / "distilled.jsonl",
        help="合格训练样本输出路径（支持断点续传，默认 data/distilled.jsonl）",
    )
    parser.add_argument(
        "--failed-output",
        type=Path,
        default=PROJECT_ROOT / "data" / "distilled_failed.jsonl",
        help="失败样本记录路径（默认 data/distilled_failed.jsonl）",
    )
    parser.add_argument(
        "--teacher-prompt",
        type=Path,
        default=PROJECT_ROOT / "prompts" / "teacher_distill_v1.txt",
        help="教师蒸馏提示词路径（默认 prompts/teacher_distill_v1.txt）",
    )
    parser.add_argument(
        "--student-system-prompt",
        type=Path,
        default=PROJECT_ROOT / "prompts" / "baseline_v1.txt",
        help="写入训练集的 system 提示词路径，必须与推理一致（默认 prompts/baseline_v1.txt）",
    )
    parser.add_argument(
        "--schema",
        type=Path,
        default=PROJECT_ROOT / "eval" / "schema.json",
        help="输出 JSON Schema 路径（默认 eval/schema.json）",
    )
    parser.add_argument(
        "--eval-cases",
        type=Path,
        default=PROJECT_ROOT / "eval" / "test_cases.jsonl",
        help="评测集路径，蒸馏前自动拦截泄露样本（默认 eval/test_cases.jsonl）",
    )
    parser.add_argument(
        "--leak-threshold",
        type=float,
        default=0.85,
        help="防评测集泄露相似度阈值（默认 0.85）",
    )
    parser.add_argument(
        "--base-url",
        type=str,
        default=os.environ.get("TEACHER_BASE_URL", "https://api.deepseek.com/v1"),
        help="OpenAI 兼容接口 Base URL（也可用环境变量 TEACHER_BASE_URL）",
    )
    parser.add_argument(
        "--model",
        type=str,
        default=os.environ.get("TEACHER_MODEL", "deepseek-chat"),
        help="教师模型名称（也可用环境变量 TEACHER_MODEL）",
    )
    parser.add_argument(
        "--api-key",
        type=str,
        default=os.environ.get("TEACHER_API_KEY") or os.environ.get("OPENAI_API_KEY", ""),
        help="API Key（默认读取 TEACHER_API_KEY 或 OPENAI_API_KEY 环境变量）",
    )
    parser.add_argument("--temperature", type=float, default=0.3, help="采样温度（默认 0.3）")
    parser.add_argument("--max-tokens", type=int, default=2048, help="最大生成 token（默认 2048）")
    parser.add_argument("--timeout", type=int, default=120, help="单次请求超时秒数（默认 120）")
    parser.add_argument("--max-retries", type=int, default=2, help="Schema 校验失败时的自动纠错重试次数（默认 2）")
    parser.add_argument("--sleep", type=float, default=0.5, help="条间休眠秒数，防触发限流（默认 0.5，单线程时生效）")
    parser.add_argument("--workers", type=int, default=1, help="并发请求线程数（默认 1；云端 API 建议 5~8 提速）")
    parser.add_argument("--limit", type=int, default=0, help="最多处理的新样本条数，0 表示不限")
    parser.add_argument(
        "--json-mode",
        action="store_true",
        help="开启 response_format={'type':'json_object'}（确认教师 API 支持时可开启）",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="干跑模式：只做输入加载、断点去重与防泄露检查，不发送 API 请求",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    if not args.dry_run and not args.api_key:
        print(
            "[错误] 未提供 API Key：请通过 `--api-key` 或环境变量 `TEACHER_API_KEY` / `OPENAI_API_KEY` 设置。",
            file=sys.stderr,
        )
        sys.exit(1)

    teacher_prompt = args.teacher_prompt.read_text(encoding="utf-8").strip()
    student_system = args.student_system_prompt.read_text(encoding="utf-8").strip()
    schema = json.loads(args.schema.read_text(encoding="utf-8"))
    eval_cases = load_eval_inputs(args.eval_cases)
    raw_items = load_raw_inputs(args.input)
    completed_users = load_completed_users(args.output)

    print(
        f"加载输入 {len(raw_items)} 条 | 已完成(断点跳过) {len(completed_users)} 条 | "
        f"评测集防泄露基准 {len(eval_cases)} 条"
    )

    pending: list[tuple[str, str]] = []
    skipped_done = 0
    skipped_dup = 0
    skipped_leak = 0
    seen_in_batch: set[str] = set()

    for item_id, text in raw_items:
        norm = normalize_text(text)
        if norm in completed_users:
            skipped_done += 1
            continue
        if norm in seen_in_batch:
            skipped_dup += 1
            continue
        leaked = check_leakage(norm, eval_cases, args.leak_threshold)
        if leaked:
            skipped_leak += 1
            print(f"  [跳过-泄露] {item_id} 与评测集 {leaked} 高度重合")
            continue
        seen_in_batch.add(norm)
        pending.append((item_id, text))

    if args.limit > 0:
        pending = pending[: args.limit]

    print(
        f"待蒸馏 {len(pending)} 条（已跳过：已完成 {skipped_done} / 批内重复 {skipped_dup} / 评测集泄露 {skipped_leak}）"
    )

    if args.dry_run:
        print("[DRY-RUN] 检查完成，未发送任何 API 请求。")
        return

    if not pending:
        print("没有需要新蒸馏的样本。")
        return

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.failed_output.parent.mkdir(parents=True, exist_ok=True)

    ok_count = 0
    fail_count = 0

    def _run_item(item_id: str, user_text: str) -> tuple[str, str, dict[str, Any] | None, list[str], str, float]:
        t0 = time.perf_counter()
        parsed, errors, raw_out = distill_one(
            user_text=user_text,
            teacher_prompt=teacher_prompt,
            schema=schema,
            base_url=args.base_url,
            model=args.model,
            api_key=args.api_key,
            temperature=args.temperature,
            max_tokens=args.max_tokens,
            timeout=args.timeout,
            json_mode=args.json_mode,
            max_retries=args.max_retries,
        )
        return item_id, user_text, parsed, errors, raw_out, time.perf_counter() - t0

    def _handle_result(
        done_idx: int,
        item_id: str,
        user_text: str,
        parsed: dict[str, Any] | None,
        errors: list[str],
        raw_out: str,
        elapsed: float,
        out_f: Any,
        fail_f: Any,
    ) -> None:
        nonlocal ok_count, fail_count
        if parsed is not None:
            record = {
                "messages": [
                    {"role": "system", "content": student_system},
                    {"role": "user", "content": user_text},
                    {"role": "assistant", "content": json.dumps(parsed, ensure_ascii=False, separators=(",", ":"))},
                ]
            }
            out_f.write(json.dumps(record, ensure_ascii=False) + "\n")
            out_f.flush()
            ok_count += 1
            stage = (parsed.get("background") or {}).get("relationship_stage", "?")
            print(f"  [{done_idx}/{len(pending)}] [OK] {item_id} | stage={stage} | {elapsed:.1f}s")
        else:
            fail_record = {
                "id": item_id,
                "user_input": user_text,
                "errors": errors,
                "last_raw_output": raw_out,
            }
            fail_f.write(json.dumps(fail_record, ensure_ascii=False) + "\n")
            fail_f.flush()
            fail_count += 1
            print(f"  [{done_idx}/{len(pending)}] [FAIL] {item_id} | {elapsed:.1f}s | {errors[0] if errors else ''}")

    with (
        args.output.open("a", encoding="utf-8") as out_f,
        args.failed_output.open("a", encoding="utf-8") as fail_f,
    ):
        if args.workers <= 1:
            for idx, (item_id, user_text) in enumerate(pending, start=1):
                res = _run_item(item_id, user_text)
                _handle_result(idx, *res, out_f, fail_f)
                if args.sleep > 0 and idx < len(pending):
                    time.sleep(args.sleep)
        else:
            print(f"启用并发蒸馏：workers={args.workers}")
            with ThreadPoolExecutor(max_workers=args.workers) as pool:
                futures = [pool.submit(_run_item, item_id, user_text) for item_id, user_text in pending]
                for done_idx, fut in enumerate(as_completed(futures), start=1):
                    res = fut.result()
                    _handle_result(done_idx, *res, out_f, fail_f)

    print(f"\n=== 蒸馏完成 === 成功：{ok_count} | 失败：{fail_count}")
    print(f"合格数据已写入：{args.output}")
    if fail_count:
        print(f"失败记录已写入：{args.failed_output}")
    print(f"下一步建议运行终检：python3 scripts/validate_dataset.py {args.output}")


if __name__ == "__main__":
    main()
