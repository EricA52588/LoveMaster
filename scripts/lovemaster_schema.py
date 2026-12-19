#!/usr/bin/env python3
"""LoveMaster standard schema dataclasses and ChatSample builder (zero third-party deps).

Centralizes the 7-field LoveMasterAnalysis structure and OpenAI messages construction
so distillation, validation, splitting, and evaluation scripts share one canonical model.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from functools import lru_cache
import json
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SYSTEM_PROMPT_PATH = PROJECT_ROOT / "prompts" / "baseline_v1.txt"
DEFAULT_SCHEMA_PATH = PROJECT_ROOT / "eval" / "schema.json"

VALID_STAGES: tuple[str, ...] = (
    "暧昧",
    "恋爱",
    "冷战",
    "分手",
    "复合",
    "现实冲突",
    "其他",
)


@lru_cache(maxsize=4)
def load_system_prompt(path: Path = DEFAULT_SYSTEM_PROMPT_PATH) -> str:
    """Load and cache the canonical system prompt text."""
    return path.read_text(encoding="utf-8").strip()


@lru_cache(maxsize=2)
def load_json_schema(path: Path = DEFAULT_SCHEMA_PATH) -> dict[str, Any]:
    """Load and cache eval/schema.json."""
    return json.loads(path.read_text(encoding="utf-8"))


@dataclass(slots=True)
class Background:
    relationship_stage: str
    summary: str

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Background:
        return cls(
            relationship_stage=str(data["relationship_stage"]),
            summary=str(data["summary"]),
        )


@dataclass(slots=True)
class TimelineItem:
    event: str
    emotion_shift: str

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TimelineItem:
        return cls(
            event=str(data["event"]),
            emotion_shift=str(data["emotion_shift"]),
        )


@dataclass(slots=True)
class PerspectiveSide:
    stated_facts: list[str]
    inferred_needs: list[str]

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PerspectiveSide:
        return cls(
            stated_facts=[str(x) for x in data["stated_facts"]],
            inferred_needs=[str(x) for x in data["inferred_needs"]],
        )


@dataclass(slots=True)
class Perspectives:
    user_side: PerspectiveSide
    partner_side: PerspectiveSide
    unknowns: list[str]

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Perspectives:
        return cls(
            user_side=PerspectiveSide.from_dict(data["user_side"]),
            partner_side=PerspectiveSide.from_dict(data["partner_side"]),
            unknowns=[str(x) for x in data["unknowns"]],
        )


@dataclass(slots=True)
class AdviceItem:
    action: str
    rationale: str
    potential_risk: str

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AdviceItem:
        return cls(
            action=str(data["action"]),
            rationale=str(data["rationale"]),
            potential_risk=str(data["potential_risk"]),
        )


@dataclass(slots=True)
class LoveMasterAnalysis:
    """Canonical 7-field structured output for LoveMaster."""

    empathy_response: str
    background: Background
    timeline: list[TimelineItem]
    conflict: str
    perspectives: Perspectives
    advice: list[AdviceItem]
    follow_up_questions: list[str]

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> LoveMasterAnalysis:
        return cls(
            empathy_response=str(data["empathy_response"]),
            background=Background.from_dict(data["background"]),
            timeline=[TimelineItem.from_dict(item) for item in data["timeline"]],
            conflict=str(data["conflict"]),
            perspectives=Perspectives.from_dict(data["perspectives"]),
            advice=[AdviceItem.from_dict(item) for item in data["advice"]],
            follow_up_questions=[str(x) for x in data["follow_up_questions"]],
        )

    @classmethod
    def from_json(cls, raw_json: str) -> LoveMasterAnalysis:
        return cls.from_dict(json.loads(raw_json))

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def to_json(self, *, pretty: bool = False) -> str:
        if pretty:
            return json.dumps(self.to_dict(), ensure_ascii=False, indent=2)
        return json.dumps(self.to_dict(), ensure_ascii=False, separators=(",", ":"))


@dataclass(slots=True)
class ChatSample:
    """Canonical 3-turn OpenAI/LLaMA-Factory training sample.

    Automatically injects the unified system prompt from prompts/baseline_v1.txt
    when `system_prompt` is not explicitly provided.
    """

    user_input: str
    analysis: LoveMasterAnalysis
    system_prompt: str | None = None

    def resolved_system_prompt(self) -> str:
        return self.system_prompt if self.system_prompt is not None else load_system_prompt()

    def to_messages_dict(self) -> dict[str, Any]:
        """Serialize to standard single-line JSONL training format."""
        return {
            "messages": [
                {"role": "system", "content": self.resolved_system_prompt()},
                {"role": "user", "content": self.user_input},
                {"role": "assistant", "content": self.analysis.to_json(pretty=False)},
            ]
        }

    def to_jsonl_line(self) -> str:
        return json.dumps(self.to_messages_dict(), ensure_ascii=False)

    def to_readable_dict(self, *, show_system: bool = False) -> dict[str, Any]:
        """Serialize to human-friendly nested dict (unwraps assistant JSON, optionally folds system)."""
        sys_text = self.resolved_system_prompt()
        return {
            "system": sys_text if show_system else f"<prompts/baseline_v1.txt ({len(sys_text)} chars)>",
            "user": self.user_input,
            "assistant": self.analysis.to_dict(),
        }

    @classmethod
    def from_messages_dict(cls, record: dict[str, Any]) -> ChatSample:
        msgs = record["messages"]
        by_role = {m["role"]: m["content"] for m in msgs if isinstance(m, dict)}
        return cls(
            user_input=str(by_role["user"]),
            analysis=LoveMasterAnalysis.from_json(str(by_role["assistant"])),
            system_prompt=str(by_role["system"]) if "system" in by_role else None,
        )
