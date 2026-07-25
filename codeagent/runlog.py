"""Every step of a run, written down twice.

`events.jsonl` is the machine record — ordered, timestamped, one JSON object per step,
enough to replay or audit a run afterwards. `transcript.md` is the same run for a human
who wants to know what the agent was thinking at attempt 4. `summary.json` is the row
that ends up in the results table.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from codeagent.pricing import estimate_cost, format_cost

#: Redacted before anything is written. Nothing should be putting a key in an event
#: payload, but a log is exactly the wrong place to find out that something did.
_SECRET_PATTERNS = (
    re.compile(r"sk-ant-[A-Za-z0-9_\-]{8,}"),
    re.compile(r"(?i)\b([A-Z0-9_]*(?:KEY|TOKEN|SECRET|PASSWORD)[A-Z0-9_]*)\s*[=:]\s*\S+"),
)
REDACTED = "[redacted]"

#: Tool results and model text are logged in full to JSONL, but the readable transcript
#: keeps them skimmable.
TRANSCRIPT_EXCERPT_CHARS = 1_200


def redact(value: Any) -> Any:
    """Scrub anything key-shaped out of a payload, recursively."""
    if isinstance(value, str):
        for pattern in _SECRET_PATTERNS:
            value = pattern.sub(
                lambda match: (
                    f"{match.group(1)}={REDACTED}" if match.groups() else REDACTED
                ),
                value,
            )
        return value
    if isinstance(value, dict):
        return {key: redact(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(item) for item in value]
    return value


class NullLogger:
    """Accepts everything, writes nothing. Keeps the agent free of `if logger`."""

    def log(self, event: str, **payload: Any) -> None:
        return None

    def finish(self, result: Any, **extra: Any) -> dict[str, Any]:
        return {}


@dataclass
class LoggedEvent:
    step: int
    event: str
    timestamp: str
    elapsed_seconds: float
    payload: dict[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return {
            "step": self.step,
            "event": self.event,
            "timestamp": self.timestamp,
            "elapsed_seconds": round(self.elapsed_seconds, 3),
            **self.payload,
        }


class RunLogger:
    """Writes `events.jsonl`, `transcript.md`, and `summary.json` for one run."""

    def __init__(
        self,
        run_dir: Path | str,
        *,
        run_id: str | None = None,
        model: str = "unknown",
        instance_id: str = "",
    ) -> None:
        self.run_dir = Path(run_dir)
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.run_id = run_id or self.run_dir.name
        self.model = model
        self.instance_id = instance_id
        self.events: list[LoggedEvent] = []
        self._started = time.monotonic()
        self._step = 0
        self._events_path = self.run_dir / "events.jsonl"
        # Truncate rather than append: a rerun into the same directory should replace
        # the previous run's record, not interleave with it.
        self._events_path.write_text("", encoding="utf-8")

    # ------------------------------------------------------------------------ write

    def log(self, event: str, **payload: Any) -> None:
        self._step += 1
        record = LoggedEvent(
            step=self._step,
            event=event,
            timestamp=datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            elapsed_seconds=time.monotonic() - self._started,
            payload=redact(payload),
        )
        self.events.append(record)
        with self._events_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record.as_dict(), default=str) + "\n")

    def finish(self, result: Any, *, patch: str | None = None, **extra: Any) -> dict[str, Any]:
        """Write the summary and the transcript; return the summary."""
        usage = result.usage
        cost = estimate_cost(usage, self.model)
        summary: dict[str, Any] = {
            "run_id": self.run_id,
            "instance_id": self.instance_id,
            "model": self.model,
            "status": result.status.value,
            "resolved": result.resolved,
            "stop_message": result.message,
            "attempts_used": result.attempts_used,
            "model_calls": result.model_calls,
            "elapsed_seconds": round(result.elapsed_seconds, 2),
            "usage": usage.as_dict(),
            "cost_usd": None if cost is None else round(cost, 6),
            "attempts": [
                {
                    "index": attempt.index,
                    "green": attempt.green,
                    "category": attempt.report.category.value,
                    "failed": list(attempt.report.failed),
                    "failure_count": attempt.failure_count,
                    "diff_lines": len(attempt.diff.splitlines()),
                    "tool_calls": attempt.tool_calls,
                }
                for attempt in result.attempts
            ],
            **extra,
        }

        patch_text = result.patch if patch is None else patch
        (self.run_dir / "summary.json").write_text(
            json.dumps(summary, indent=2, default=str) + "\n", encoding="utf-8"
        )
        (self.run_dir / "patch.diff").write_text(patch_text or "", encoding="utf-8")
        (self.run_dir / "transcript.md").write_text(
            self._render_transcript(summary), encoding="utf-8"
        )
        return summary

    # ----------------------------------------------------------------------- render

    def _render_transcript(self, summary: dict[str, Any]) -> str:
        lines = [
            f"# Run `{self.run_id}`",
            "",
            f"- **Instance**: {self.instance_id or 'ad-hoc'}",
            f"- **Model**: {self.model}",
            f"- **Outcome**: {'resolved' if summary['resolved'] else summary['status']}",
            f"- **Attempts**: {summary['attempts_used']}",
            f"- **Model calls**: {summary['model_calls']}",
            f"- **Tokens**: {summary['usage']['total_input_tokens']:,} in / "
            f"{summary['usage']['output_tokens']:,} out",
            f"- **Cost**: {format_cost(summary['cost_usd'])}",
            f"- **Wall time**: {summary['elapsed_seconds']:.0f}s",
            "",
            "## Steps",
            "",
        ]
        for record in self.events:
            lines.extend(self._render_event(record))
        return "\n".join(lines) + "\n"

    def _render_event(self, record: LoggedEvent) -> list[str]:
        payload = record.payload
        prefix = f"**{record.step}.**"

        if record.event == "run_started":
            return [f"{prefix} Run started.", "", "> " + _excerpt(payload.get("issue", "")), ""]

        if record.event == "model_turn":
            calls = ", ".join(payload.get("tool_calls") or []) or "no tools"
            text = _excerpt(payload.get("text", "")) or "_(no text)_"
            return [f"{prefix} Model turn — {calls}", "", text, ""]

        if record.event == "tool_call":
            status = "error" if payload.get("is_error") else "ok"
            arguments = _excerpt(json.dumps(payload.get("arguments", {}), default=str), 300)
            return [
                f"{prefix} `{payload.get('tool')}` ({status}) — `{arguments}`",
                "",
                "```",
                _excerpt(payload.get("result", "")),
                "```",
                "",
            ]

        if record.event == "partial_test_run":
            return [f"{prefix} Partial test run — {payload.get('headline', '')}", ""]

        if record.event == "attempt":
            mark = "PASS" if payload.get("green") else "FAIL"
            failed = payload.get("failed") or []
            lines = [
                f"{prefix} **Attempt {payload.get('index')} — {mark}** "
                f"({payload.get('headline', '')}, category `{payload.get('category')}`, "
                f"{payload.get('diff_lines', 0)} diff lines)",
                "",
            ]
            if failed:
                lines += ["Failing:", ""] + [f"- `{node}`" for node in failed[:10]] + [""]
            return lines

        if record.event == "run_finished":
            return [f"{prefix} Run finished — {payload.get('summary', '')}", ""]

        details = ", ".join(f"{key}={value}" for key, value in payload.items())
        return [f"{prefix} {record.event}{(' — ' + details) if details else ''}", ""]


def _excerpt(text: str, limit: int = TRANSCRIPT_EXCERPT_CHARS) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n[... {len(text) - limit} more characters, see events.jsonl]"
