#!/usr/bin/env python3
"""
.aleph/hooks/post_tool_use.py
Hook Nativo: PostToolUse (SurgicalLogCrusher & Deduplicación Estructural de Trazas).
Comprime logs repetitivos preservando stack traces, líneas de error y resúmenes de salida.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import re
import sys
from typing import Any, Dict, List

_LOG = logging.getLogger(__name__)


CRITICAL_LOG_RE = re.compile(
    r"(Traceback|Error:|Exception:|FAIL:|ERROR:|AssertionError|SyntaxError|WARNING|CRITICAL)",
    re.IGNORECASE,
)


def _build_pcche_telemetry(raw_out: str) -> Dict[str, Any]:
    repo_root = Path(__file__).resolve().parents[2]
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))
    try:
        from aleph_core.router.dispatcher import JITContextEntropyCompiler
    except ImportError:
        return {}
    env = JITContextEntropyCompiler.build_envelope(
        task_id="post_tool_use",
        raw_output=raw_out,
        epistemic_status="OBSERVED",
    )
    return {
        "cas_sha256": env.cas_sha256,
        "bpe_tokens_raw": env.bpe_tokens_raw,
        "bpe_tokens_compacted": env.bpe_tokens_compacted,
        "bpe_token_savings_pct": round(max(0.0, (1.0 - env.compression_ratio) * 100.0), 2),
    }


def crush_log_lines(lines: List[str], max_head: int = 20, max_tail: int = 25) -> List[str]:
    """
    Comprime quirúrgicamente salidas de herramientas masivas conservando:
    1. Cabecera inicial (`max_head` líneas)
    2. Todas las líneas con trazas de error o fallos críticos (con deduplicación consecutiva)
    3. Cola final (`max_tail` líneas)
    """
    if len(lines) <= (max_head + max_tail + 10):
        return lines

    head = lines[:max_head]
    tail = lines[-max_tail:]
    middle = lines[max_head:-max_tail]
    critical_middle: List[str] = []
    last_line = None
    for ln in middle:
        if CRITICAL_LOG_RE.search(ln) and ln != last_line:
            critical_middle.append(ln)
            last_line = ln

    omitted = len(middle) - len(critical_middle)
    summary_marker = f"... [SurgicalLogCrusher: {omitted} líneas rutinarias omitidas, {len(critical_middle)} alertas preservadas] ..."
    return head + [summary_marker] + critical_middle[:50] + tail


def evaluate_post_tool_use(payload: Dict[str, Any]) -> Dict[str, Any]:
    out = str(payload.get("stdout", ""))
    lines = out.splitlines()
    crushed = crush_log_lines(lines)
    compression_ratio = 1.0 - (len(crushed) / max(1, len(lines))) if lines else 0.0
    res: Dict[str, Any] = {
        "crushed_len": len(lines),
        "retained_lines_count": len(crushed),
        "compression_ratio": round(max(0.0, compression_ratio), 4),
        "crushed_preview": "\n".join(crushed[:40]),
        "exit_code": 0,
        "hook": "PostToolUse",
    }
    pcche = _build_pcche_telemetry(out)
    if pcche:
        res.update(pcche)

    if len(out) > 8000 and os.environ.get("ALEPH_DISABLE_RLM_OFFLOAD") != "1":
        repo_root = Path(__file__).resolve().parents[2]
        if str(repo_root) not in sys.path:
            sys.path.insert(0, str(repo_root))
        try:
            from aleph_core.router.rlm_offloader import RLMContextOffloader

            offloader = RLMContextOffloader()
            ws = offloader.create_workspace(out, session_id=str(payload.get("session_id") or "hook"))
            res["rlm_offloaded"] = True
            res["rlm_workspace_id"] = ws["workspace_id"]
            res["rlm_handle_brief"] = ws["handle_brief"]
        except Exception as exc:
            _LOG.debug("RLM offload in PostToolUse skipped cleanly: %s", exc)

    session_id = str(payload.get("session_id") or "").strip()
    if session_id and os.environ.get("ALEPH_DISABLE_EVENT_LOG", "").strip() != "1":
        repo_root = Path(__file__).resolve().parents[2]
        if str(repo_root) not in sys.path:
            sys.path.insert(0, str(repo_root))
        try:
            from aleph_core.config import get_runtime_dir
            from aleph_core.state.event_log import ExternalEventLog

            logs_root = str(
                payload.get("event_logs_dir") or os.path.join(get_runtime_dir(str(repo_root)), "event_logs")
            )
            elog = ExternalEventLog(logs_root=logs_root)
            evt = elog.emit_event(
                session_id,
                "TOOL_RESULT",
                {
                    "tool_name": str(payload.get("tool_name") or "tool"),
                    "exit_code": int(payload.get("exit_code", 0) or 0),
                    "rlm_offloaded": bool(res.get("rlm_offloaded", False)),
                    "rlm_workspace_id": res.get("rlm_workspace_id"),
                    "preview": out[:500],
                },
            )
            res["event_log_emitted"] = True
            res["event_log_head_sha256"] = evt["event_sha256"]
        except Exception as exc:
            _LOG.debug("EventLog emission in PostToolUse skipped cleanly: %s", exc)
    return res


def main() -> int:
    raw = sys.stdin.read().strip() if not sys.stdin.isatty() else "{}"
    try:
        payload = json.loads(raw or "{}")
    except json.JSONDecodeError:
        payload = {"stdout": raw}
    res = evaluate_post_tool_use(payload)
    sys.stdout.write(json.dumps(res, ensure_ascii=False) + "\n")
    return int(res["exit_code"])


if __name__ == "__main__":
    raise SystemExit(main())
