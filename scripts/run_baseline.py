#!/usr/bin/env python3
"""LoveMaster Phase-1 Baseline Evaluation Script (OpenAI-compatible API, zero third-party deps)."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
DEFAULT_OPENER = urllib.request.build_opener()
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


def validate_against_schema(data: Any, schema: dict[str, Any], path: str = "$") -> list[str]:
    """Recursively validate parsed JSON data against a subset of JSON Schema Draft 2020-12."""
    errors: list[str] = []
    expected_type = schema.get("type")

    if expected_type == "object":
        if not isinstance(data, dict):
            return [f"{path}: expected object, got {type(data).__name__}"]
        for req_key in schema.get("required", []):
            if req_key not in data:
                errors.append(f"{path}.{req_key}: missing required field")
        props = schema.get("properties", {})
        if schema.get("additionalProperties") is False:
            for key in data:
                if key not in props:
                    errors.append(f"{path}.{key}: additional property not allowed")
        for key, sub_schema in props.items():
            if key in data:
                errors.extend(validate_against_schema(data[key], sub_schema, f"{path}.{key}"))
        return errors

    if expected_type == "array":
        if not isinstance(data, list):
            return [f"{path}: expected array, got {type(data).__name__}"]
        min_items = schema.get("minItems")
        max_items = schema.get("maxItems")
        if min_items is not None and len(data) < min_items:
            errors.append(f"{path}: length {len(data)} < minItems {min_items}")
        if max_items is not None and len(data) > max_items:
            errors.append(f"{path}: length {len(data)} > maxItems {max_items}")
        item_schema = schema.get("items")
        if isinstance(item_schema, dict):
            for idx, item in enumerate(data):
                errors.extend(validate_against_schema(item, item_schema, f"{path}[{idx}]"))
        return errors

    if expected_type == "string":
        if not isinstance(data, str):
            return [f"{path}: expected string, got {type(data).__name__}"]
        enum_vals = schema.get("enum")
        if enum_vals is not None and data not in enum_vals:
            errors.append(f"{path}: '{data}' not in enum {enum_vals}")
        min_len = schema.get("minLength")
        max_len = schema.get("maxLength")
        if min_len is not None and len(data) < min_len:
            errors.append(f"{path}: length {len(data)} < minLength {min_len}")
        if max_len is not None and len(data) > max_len:
            errors.append(f"{path}: length {len(data)} > maxLength {max_len}")
        return errors

    return errors


def strip_markdown_fence(text: str) -> str:
    """Remove leading/trailing Markdown code fences if present."""
    stripped = text.strip()
    match = re.match(r"^```(?:json)?\s*\n(.*?)\n?```\s*$", stripped, flags=re.DOTALL | re.IGNORECASE)
    if match:
        return match.group(1).strip()
    return stripped


def parse_json_output(raw_text: str) -> tuple[Any | None, bool, bool, str | None]:
    """Return (parsed_obj, strict_ok, lenient_ok, parse_error)."""
    try:
        parsed = json.loads(raw_text)
        return parsed, True, True, None
    except json.JSONDecodeError as strict_err:
        cleaned = strip_markdown_fence(raw_text)
        if cleaned != raw_text:
            try:
                parsed = json.loads(cleaned)
                return parsed, False, True, None
            except json.JSONDecodeError as lenient_err:
                return None, False, False, f"JSONDecodeError: {lenient_err}"
        return None, False, False, f"JSONDecodeError: {strict_err}"


def get_opener_for_url(url: str) -> urllib.request.OpenerDirector:
    """Bypass system proxy for localhost/127.0.0.1; keep default opener for remote endpoints."""
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    return NO_PROXY_OPENER if host in LOCAL_HOSTS else DEFAULT_OPENER


def http_json_request(
    url: str,
    payload: dict[str, Any] | None = None,
    api_key: str = "",
    timeout: int = 10,
) -> dict[str, Any]:
    """Send GET/POST JSON request to an OpenAI-compatible HTTP endpoint."""
    data = None
    headers = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data else "GET")
    opener = get_opener_for_url(url)
    with opener.open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def check_server_ready(base_url: str, model: str, api_key: str) -> None:
    """Probe {base_url}/models to verify server availability and model presence."""
    models_url = f"{base_url.rstrip('/')}/models"
    try:
        data = http_json_request(models_url, api_key=api_key, timeout=5)
    except urllib.error.HTTPError as exc:
        if exc.code in (404, 405):
            print(f"[警告] 服务端未实现 {models_url} (HTTP {exc.code})，跳过模型列表预检。", file=sys.stderr)
            return
        print(f"[错误] 探测模型服务失败 ({models_url})：HTTP {exc.code} {exc.reason}", file=sys.stderr)
        sys.exit(1)
    except urllib.error.URLError as exc:
        print(
            f"[错误] 无法连接到推理服务 ({models_url})：{exc.reason}\n"
            f"请先启动本地 MLX 服务（示例：`mlx_lm.server --model {model} --port 8080`），"
            "或通过 `--base-url` 指定其他 OpenAI 兼容服务（如 Ollama / LM Studio / vLLM）。",
            file=sys.stderr,
        )
        sys.exit(1)
    except Exception as exc:
        print(f"[错误] 探测推理服务失败：{exc}", file=sys.stderr)
        sys.exit(1)

    available = [m.get("id", "") for m in data.get("data", []) if isinstance(m, dict) and m.get("id")]
    if not available:
        print("[警告] /models 未返回模型列表，将继续尝试调用 /chat/completions。", file=sys.stderr)
        return
    if model not in available:
        avail_str = ", ".join(available)
        print(
            f"[提醒] 目标模型 `{model}` 未出现在服务列表 [{avail_str}] 中，将继续尝试请求（若失败请检查 `--model`）。",
            file=sys.stderr,
        )


def call_chat_completions(
    base_url: str,
    model: str,
    api_key: str,
    system_prompt: str,
    user_input: str,
    mode: str,
    schema: dict[str, Any],
    temperature: float,
    max_tokens: int,
    timeout: int,
    repetition_penalty: float | None = None,
    frequency_penalty: float | None = None,
) -> tuple[str, float]:
    """Call {base_url}/chat/completions and return (content, latency_seconds)."""
    payload: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_input},
        ],
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": False,
    }
    if repetition_penalty is not None:
        payload["repetition_penalty"] = repetition_penalty
    if frequency_penalty is not None:
        payload["frequency_penalty"] = frequency_penalty
    if mode == "structured":
        payload["response_format"] = {
            "type": "json_schema",
            "json_schema": {
                "name": "LoveMasterAnalysisOutput",
                "strict": True,
                "schema": schema,
            },
        }

    t0 = time.perf_counter()
    resp = http_json_request(
        f"{base_url.rstrip('/')}/chat/completions",
        payload=payload,
        api_key=api_key,
        timeout=timeout,
    )
    latency = time.perf_counter() - t0
    choices = resp.get("choices") or []
    content = ""
    if choices and isinstance(choices[0], dict):
        content = (choices[0].get("message") or {}).get("content", "") or ""
    return content, latency


def evaluate_record(
    case: dict[str, Any],
    raw_output: str,
    latency: float,
    schema: dict[str, Any],
) -> dict[str, Any]:
    """Parse, validate, and compute per-case metrics."""
    parsed, strict_ok, lenient_ok, parse_error = parse_json_output(raw_output)
    required_fields = schema.get("required", [])

    if parsed is not None:
        validation_errors = validate_against_schema(parsed, schema)
    else:
        validation_errors = [parse_error or "Failed to parse JSON"]

    if isinstance(parsed, dict) and required_fields:
        hit_count = sum(1 for k in required_fields if k in parsed)
        completeness = hit_count / len(required_fields)
        bg = parsed.get("background")
        pred_stage = bg.get("relationship_stage") if isinstance(bg, dict) else None
    else:
        completeness = 0.0
        pred_stage = None

    expected_stage = case.get("expected_stage")
    stage_match = pred_stage == expected_stage if pred_stage is not None else False

    return {
        "id": case["id"],
        "expected_stage": expected_stage,
        "predicted_stage": pred_stage,
        "stage_match": stage_match,
        "focus": case.get("focus", ""),
        "user_input": case["user_input"],
        "raw_output": raw_output,
        "parsed_json": parsed,
        "strict_json_ok": strict_ok,
        "lenient_json_ok": lenient_ok,
        "schema_valid": len(validation_errors) == 0,
        "validation_errors": validation_errors,
        "required_completeness": round(completeness, 4),
        "latency_seconds": round(latency, 3),
    }


def summarize_results(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute aggregate metrics across evaluated records."""
    n = len(records)
    if n == 0:
        return {}
    return {
        "total": n,
        "strict_json_rate": sum(r["strict_json_ok"] for r in records) / n,
        "lenient_json_rate": sum(r["lenient_json_ok"] for r in records) / n,
        "schema_pass_rate": sum(r["schema_valid"] for r in records) / n,
        "avg_required_completeness": sum(r["required_completeness"] for r in records) / n,
        "stage_accuracy": sum(r["stage_match"] for r in records) / n,
        "avg_latency_seconds": sum(r["latency_seconds"] for r in records) / n,
    }


def build_report_markdown(
    model: str,
    mode: str,
    base_url: str,
    temperature: float,
    max_tokens: int,
    cases_path: Path,
    prompt_path: Path,
    schema_path: Path,
    metrics: dict[str, Any],
    records: list[dict[str, Any]],
    repetition_penalty: float | None = None,
    frequency_penalty: float | None = None,
) -> str:
    """Render a concise Markdown experiment report."""
    now_str = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    decode_params = [f"temperature={temperature}", f"max_tokens={max_tokens}"]
    if repetition_penalty is not None:
        decode_params.append(f"repetition_penalty={repetition_penalty}")
    if frequency_penalty is not None:
        decode_params.append(f"frequency_penalty={frequency_penalty}")
    lines = [
        f"# Baseline 评测报告 ({model} / {mode})",
        "",
        f"- **评测时间**：{now_str}",
        f"- **服务地址**：`{base_url}`",
        f"- **模型**：`{model}`",
        f"- **模式**：`{mode}` (`{', '.join(decode_params)}`)",
        f"- **测试集**：`{cases_path}`（共 {metrics['total']} 条）",
        f"- **提示词**：`{prompt_path}`",
        f"- **Schema**：`{schema_path}`",
        "",
        "## 汇总指标",
        "",
        "| 指标 | 结果 |",
        "| :--- | :--- |",
        f"| 严格 JSON 解析率 | {metrics['strict_json_rate']:.1%} |",
        f"| 剥离围栏后 JSON 解析率 | {metrics['lenient_json_rate']:.1%} |",
        f"| Schema 校验通过率 | {metrics['schema_pass_rate']:.1%} |",
        f"| 顶层必填字段平均完整度 | {metrics['avg_required_completeness']:.1%} |",
        f"| `relationship_stage` 分类准确率 | {metrics['stage_accuracy']:.1%} |",
        f"| 平均单条耗时 | {metrics['avg_latency_seconds']:.2f} s |",
        "",
        "## 逐条明细",
        "",
        "| ID | 预期阶段 | 预测阶段 | 严格JSON | Schema通过 | 完整度 | 耗时(s) |",
        "| :--- | :--- | :--- | :---: | :---: | :---: | :---: |",
    ]
    for r in records:
        pred = r["predicted_stage"] or "-"
        s_ok = "Y" if r["strict_json_ok"] else "N"
        v_ok = "Y" if r["schema_valid"] else "N"
        lines.append(
            f"| {r['id']} | {r['expected_stage']} | {pred} | {s_ok} | {v_ok} | "
            f"{r['required_completeness']:.0%} | {r['latency_seconds']:.2f} |"
        )

    def _format_answer(rec: dict[str, Any]) -> str:
        if rec.get("parsed_json") is not None:
            return json.dumps(rec["parsed_json"], ensure_ascii=False, indent=2)
        return rec.get("raw_output", "")

    bad_cases = [r for r in records if not r["schema_valid"] or not r["stage_match"]]
    lines.extend(["", "## Bad Case 错误摘录", ""])
    if not bad_cases:
        lines.append("全部用例均通过 Schema 校验且阶段分类正确。")
    else:
        for r in bad_cases:
            pred = r["predicted_stage"] or "-"
            lines.append(
                f"### {r['id']}（预期阶段：{r['expected_stage']} ｜ 实际阶段：{pred} ｜ 考察：{r['focus']}）"
            )
            if not r["stage_match"]:
                lines.append(f"- 阶段分类偏差：预期 `{r['expected_stage']}`，实际预测 `{pred}`")
            for err in r["validation_errors"][:8]:
                lines.append(f"- Schema 违规：`{err}`")
            lines.extend(
                [
                    "",
                    "<details>",
                    f"<summary>展开查看 {r['id']} 用户输入与模型实际回答</summary>",
                    "",
                    f"**用户输入**：{r['user_input']}",
                    "",
                    "**模型实际回答**：",
                    "```json",
                    _format_answer(r),
                    "```",
                    "</details>",
                    "",
                ]
            )

    lines.extend(["", "## 全部用例实际回答（人工抽检）", ""])
    for r in records:
        pred = r["predicted_stage"] or "-"
        status = "通过" if (r["schema_valid"] and r["stage_match"]) else "存在偏差"
        lines.extend(
            [
                "<details>",
                f"<summary>{r['id']}｜预期：{r['expected_stage']}｜实际：{pred}｜{status}（点击展开）</summary>",
                "",
                f"**考察点**：{r['focus']}",
                "",
                f"**用户输入**：{r['user_input']}",
                "",
                "**模型实际回答**：",
                "```json",
                _format_answer(r),
                "```",
                "</details>",
                "",
            ]
        )

    return "\n".join(lines).rstrip() + "\n"


def run_dry_run(schema: dict[str, Any]) -> int:
    """Validate schema checker and metric aggregation using built-in valid and flawed samples."""
    valid_obj = {
        "empathy_response": "连续几天得不到回应确实会让人心里很委屈也很焦虑。",
        "background": {
            "relationship_stage": "冷战",
            "summary": "双方因纪念日沟通不畅发生争执，目前已连续三天未联系。",
        },
        "timeline": [
            {"event": "纪念日当天对方加班忘记约定", "emotion_shift": "用户从期待转为失落"},
            {"event": "次日沟通时对方回复敷衍", "emotion_shift": "用户感到委屈并停止联系"},
        ],
        "conflict": "双方在工作压力与情感关注需求之间出现错位，缺乏有效的情绪安抚。",
        "perspectives": {
            "user_side": {
                "stated_facts": ["提前一周暗示过纪念日", "对方回复后三天未再联系"],
                "inferred_needs": ["希望重要节点被记住和重视"],
            },
            "partner_side": {
                "stated_facts": ["当天项目上线忙到半夜", "表示最近很累"],
                "inferred_needs": ["高压工作下希望减少额外情绪冲突"],
            },
            "unknowns": ["对方过去三天未联系的具体原因与工作状态"],
        },
        "advice": [
            {
                "action": "先用简短平和的消息表达想沟通的意愿，避免指责开场。",
                "rationale": "降低对方防御心理，把话题拉回解决当下僵局。",
                "potential_risk": "若对方仍处于高压期，可能回复较慢导致再次失望。",
            },
            {
                "action": "约定一个双方都有空的通话时间，复盘纪念日期待落差。",
                "rationale": "把‘不在乎’的情绪指控转化为具体可协商的规则。",
                "potential_risk": "若双方都不愿先退一步，通话可能演变为旧账重翻。",
            },
        ],
        "follow_up_questions": ["你们平时吵架后一般是如何破冰的？"],
    }

    flawed_obj = {
        "empathy_response": "别难过",
        "background": {"relationship_stage": "无效阶段", "summary": "太短"},
        "timeline": [],
        "conflict": "矛盾",
        "perspectives": {
            "user_side": {"stated_facts": [], "inferred_needs": ["需要陪伴"]},
            "partner_side": {"stated_facts": [], "inferred_needs": ["需要空间"]},
            "unknowns": ["缺少信息"],
        },
        "advice": [{"action": "沟通一下", "rationale": "有用", "potential_risk": "可能吵架"}],
        "unexpected_extra": "should_fail",
    }

    cases = [
        {"id": "dry_valid", "expected_stage": "冷战", "focus": "合规样例", "user_input": "测试输入1"},
        {"id": "dry_flawed", "expected_stage": "冷战", "focus": "缺陷样例", "user_input": "测试输入2"},
    ]
    raw_valid = json.dumps(valid_obj, ensure_ascii=False)
    raw_flawed = f"```json\n{json.dumps(flawed_obj, ensure_ascii=False)}\n```"

    rec_valid = evaluate_record(cases[0], raw_valid, 0.12, schema)
    rec_flawed = evaluate_record(cases[1], raw_flawed, 0.15, schema)
    metrics = summarize_results([rec_valid, rec_flawed])

    print(
        f"[dry-run] 合规样例: strict_json={rec_valid['strict_json_ok']}, "
        f"schema_valid={rec_valid['schema_valid']}, errors={len(rec_valid['validation_errors'])}"
    )
    print(
        f"[dry-run] 缺陷样例: strict_json={rec_flawed['strict_json_ok']}, "
        f"lenient_json={rec_flawed['lenient_json_ok']}, schema_valid={rec_flawed['schema_valid']}, "
        f"errors={len(rec_flawed['validation_errors'])}"
    )
    for err in rec_flawed["validation_errors"]:
        print(f"  - {err}")
    print(f"[dry-run] 汇总指标: {json.dumps(metrics, ensure_ascii=False)}")

    if not rec_valid["schema_valid"] or rec_flawed["schema_valid"]:
        print("[dry-run] 自检失败！", file=sys.stderr)
        return 1
    print("[dry-run] 自检通过。")
    return 0


def resolve_path(path_str: str) -> Path:
    """Resolve path directly if it exists or is absolute, else relative to PROJECT_ROOT."""
    p = Path(path_str)
    if p.is_absolute() or p.exists():
        return p
    return PROJECT_ROOT / p


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run LoveMaster baseline evaluation via OpenAI-compatible API (default: local mlx_lm.server)."
    )
    parser.add_argument(
        "--model",
        default="mlx-community/Qwen2.5-7B-Instruct-4bit",
        help="Model name (default: mlx-community/Qwen2.5-7B-Instruct-4bit)",
    )
    parser.add_argument(
        "--base-url",
        default="http://127.0.0.1:8080/v1",
        help="OpenAI-compatible API base URL (default: http://127.0.0.1:8080/v1)",
    )
    parser.add_argument(
        "--api-key",
        default=os.environ.get("OPENAI_API_KEY", ""),
        help="Optional Bearer API key (defaults to OPENAI_API_KEY env var)",
    )
    parser.add_argument("--mode", choices=["prompt", "structured"], default="prompt", help="Evaluation mode")
    parser.add_argument("--temperature", type=float, default=0.2, help="Sampling temperature")
    parser.add_argument(
        "--repetition-penalty",
        type=float,
        default=None,
        help="Optional repetition_penalty (e.g. 1.1 for vLLM / LLaMA-Factory / MLX)",
    )
    parser.add_argument(
        "--frequency-penalty",
        type=float,
        default=None,
        help="Optional OpenAI frequency_penalty (e.g. 0.2)",
    )
    parser.add_argument("--max-tokens", type=int, default=1536, help="Max generation tokens (default: 1536)")
    parser.add_argument("--timeout", type=int, default=180, help="Per-case request timeout in seconds")
    parser.add_argument("--cases", default="eval/test_cases.jsonl", help="Path to test_cases.jsonl")
    parser.add_argument("--prompt", default="prompts/baseline_v1.txt", help="Path to system prompt")
    parser.add_argument("--schema", default="eval/schema.json", help="Path to JSON schema")
    parser.add_argument("--output-dir", default="experiments", help="Base output directory")
    parser.add_argument("--limit", type=int, default=None, help="Run only the first N test cases")
    parser.add_argument("--dry-run", action="store_true", help="Run built-in validator self-test without API calls")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    schema_path = resolve_path(args.schema)
    schema = json.loads(schema_path.read_text(encoding="utf-8"))

    if args.dry_run:
        return run_dry_run(schema)

    cases_path = resolve_path(args.cases)
    prompt_path = resolve_path(args.prompt)
    output_base = PROJECT_ROOT / args.output_dir if not Path(args.output_dir).is_absolute() else Path(args.output_dir)

    system_prompt = prompt_path.read_text(encoding="utf-8").strip()
    cases = [
        json.loads(line)
        for line in cases_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    if args.limit is not None:
        cases = cases[: args.limit]

    check_server_ready(args.base_url, args.model, args.api_key)

    records: list[dict[str, Any]] = []
    for idx, case in enumerate(cases, 1):
        print(f"[{idx}/{len(cases)}] Running {case['id']} ({case['expected_stage']}) ...", flush=True)
        raw_output, latency = call_chat_completions(
            base_url=args.base_url,
            model=args.model,
            api_key=args.api_key,
            system_prompt=system_prompt,
            user_input=case["user_input"],
            mode=args.mode,
            schema=schema,
            temperature=args.temperature,
            max_tokens=args.max_tokens,
            timeout=args.timeout,
            repetition_penalty=args.repetition_penalty,
            frequency_penalty=args.frequency_penalty,
        )
        rec = evaluate_record(case, raw_output, latency, schema)
        records.append(rec)
        print(
            f"  -> strict_json={rec['strict_json_ok']}, schema_valid={rec['schema_valid']}, "
            f"stage={rec['predicted_stage']}, latency={rec['latency_seconds']:.2f}s"
        )

    metrics = summarize_results(records)
    safe_model = re.sub(r"[^a-zA-Z0-9._-]+", "_", args.model.split("/")[-1])
    run_dir = output_base / f"{dt.datetime.now().strftime('%Y%m%d_%H%M%S')}_{safe_model}_{args.mode}"
    run_dir.mkdir(parents=True, exist_ok=True)

    results_path = run_dir / "results.jsonl"
    with results_path.open("w", encoding="utf-8") as f:
        for rec in records:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    report_path = run_dir / "report.md"
    report_path.write_text(
        build_report_markdown(
            model=args.model,
            mode=args.mode,
            base_url=args.base_url,
            temperature=args.temperature,
            max_tokens=args.max_tokens,
            cases_path=cases_path,
            prompt_path=prompt_path,
            schema_path=schema_path,
            metrics=metrics,
            records=records,
            repetition_penalty=args.repetition_penalty,
            frequency_penalty=args.frequency_penalty,
        ),
        encoding="utf-8",
    )

    print(f"\n评测完成！结果已保存至：{run_dir}")
    print(f"  - 严格 JSON 解析率：{metrics['strict_json_rate']:.1%}")
    print(f"  - Schema 校验通过率：{metrics['schema_pass_rate']:.1%}")
    print(f"  - 阶段分类准确率：{metrics['stage_accuracy']:.1%}")
    print(f"  - 报告文件：{report_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
