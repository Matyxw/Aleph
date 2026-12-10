#!/usr/bin/env python3
"""
El Aleph v33: Puente de Hooks Antigravity IDE (`--hook`) + Delegación MCP canónica.
===================================================================================
Única fuente de verdad del servidor MCP: `aleph_core.engine.AlephUniversalMCPServer`.
Este módulo actúa exclusivamente como runner limpio de lifecycle hooks de Antigravity/IDE:
`SessionStart`, `PreInvocation`, `PostInvocation`, `UserPromptSubmit`, `PreToolUse`,
`PostToolUse` y `Stop`.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import sys
from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_LOG = logging.getLogger(__name__)

if sys.platform == "win32":
    for _stream in (sys.stdin, sys.stdout, sys.stderr):
        try:
            if hasattr(_stream, "reconfigure"):
                _stream.reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError) as _exc:
            sys.stderr.write(f"[aleph_hook] utf-8 reconfigure skipped: {_exc}\n")

_ALEPH_ROOT = Path(__file__).resolve().parent.parent
_REPO_ROOT = _ALEPH_ROOT.parent
for _p in (str(_REPO_ROOT), str(_ALEPH_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from aleph_core.config import get_runtime_dir  # noqa: E402
from hooks.user_prompt_submit import evaluate_user_prompt  # noqa: E402
from hooks.pre_tool_use import evaluate_pre_tool_use  # noqa: E402
from hooks.post_tool_use import evaluate_post_tool_use  # noqa: E402
from hooks.stop_gate import evaluate_stop_gate  # noqa: E402

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


def _to_json_serializable(obj: Any) -> Any:
    if obj is None or isinstance(obj, (str, int, float, bool)):
        return obj
    if is_dataclass(obj) and not isinstance(obj, type):
        return _to_json_serializable(asdict(obj))
    if hasattr(obj, "model_dump") and callable(obj.model_dump):
        return _to_json_serializable(obj.model_dump())
    if hasattr(obj, "to_dict") and callable(obj.to_dict):
        return _to_json_serializable(obj.to_dict())
    if isinstance(obj, dict):
        return {str(k): _to_json_serializable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set, frozenset)):
        return [_to_json_serializable(item) for item in obj]
    if isinstance(obj, Path):
        return str(obj)
    return str(obj)


def _crush_log(raw: str, max_lines: int = 100) -> Dict[str, Any]:
    lines = _ANSI_RE.sub("", str(raw or "")).splitlines()
    dedup: List[str] = []
    for ln in lines:
        if not dedup or dedup[-1] != ln:
            dedup.append(ln)
    if len(dedup) > max_lines:
        half = max_lines // 2
        dedup = dedup[:half] + [f"... [{len(dedup) - max_lines} lineas omitidas] ..."] + dedup[-half:]
    crushed = "\n".join(dedup)
    ratio = round(len(crushed) / max(1, len(raw or "")), 4)
    return {"crushed_text": crushed, "metrics": {"compression_ratio": ratio, "retained_lines": len(dedup)}}


class AlephIDEHooksRunner:
    """Ejecuta lifecycle hooks nativos de Antigravity/IDE delegando en `.aleph/hooks/*`."""

    DANGEROUS_CMD_PATTERNS = [
        re.compile(r"\brm\s+-rf\s+/(?:\s|$)"),
        re.compile(r"\bgit\s+reset\s+--hard\b"),
        re.compile(r"\bgit\s+push\s+.*--force\b"),
        re.compile(r"\bgit\s+clean\s+-[a-zA-Z]*f\b"),
        re.compile(r"\bformat\s+[a-zA-Z]:"),
    ]

    def __init__(self, omega: Optional[Any] = None, server: Optional[Any] = None) -> None:
        _ = (omega, server)

    def execute_hook(self, event_name: str, payload: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        if event_name == "UserPromptSubmit":
            res = self._on_user_prompt_submit(payload)
            res["decision"] = "allow"
            return 0, res
        if event_name == "PreToolUse":
            res = self._on_pre_tool_use(payload)
            if res.get("decision") == "block" or not res.get("continue", True):
                res["decision"] = "block"
                return 2, res
            res["decision"] = "allow"
            return 0, res
        if event_name == "PostToolUse":
            tool_resp = payload.get("tool_response", {})
            stdout = tool_resp.get("stdout", "") if isinstance(tool_resp, dict) else (tool_resp if isinstance(tool_resp, str) else "")
            stderr = tool_resp.get("stderr", "") if isinstance(tool_resp, dict) else ""
            exit_code = tool_resp.get("exit_code", 0) if isinstance(tool_resp, dict) else 0
            crushed = _crush_log(f"{stdout}\n{stderr}".strip())
            red_pct = round((1.0 - crushed["metrics"]["compression_ratio"]) * 100.0, 1)
            return 0, {
                "decision": "allow",
                "hookSpecificOutput": {
                    "crushedLog": f"[TERM:EXIT_{exit_code}|{red_pct:.1f}%]\n{crushed['crushed_text']}",
                    "reductionPct": red_pct,
                },
            }
        return 0, self.run_hook(event_name, payload)

    def run_hook(self, event_name: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        safe_payload = payload if isinstance(payload, dict) else {}
        if event_name == "SessionStart":
            return self._on_session_start(safe_payload)
        if event_name == "PreInvocation":
            return self._on_pre_invocation(safe_payload)
        if event_name == "PostInvocation":
            return {"injectSteps": [], "terminationBehavior": ""}
        if event_name == "UserPromptSubmit":
            return self._on_user_prompt_submit(safe_payload)
        if event_name == "PreToolUse":
            return self._on_pre_tool_use(safe_payload)
        if event_name == "PostToolUse":
            if isinstance(safe_payload.get("toolCall"), dict):
                return {}
            return self._on_post_tool_use(safe_payload)
        if event_name == "Stop":
            if "terminationReason" in safe_payload or "executionNum" in safe_payload:
                return self._on_agy_stop(safe_payload)
            return self._on_stop(safe_payload)
        return {"continue": True}

    def _hook_already_injected(self, payload: Dict[str, Any], event_name: str, key_material: str) -> bool:
        conv_id = str(payload.get("conversationId") or payload.get("sessionId") or "")
        if not conv_id:
            return False
        digest = hashlib.sha256(f"{conv_id}|{event_name}|{key_material}".encode("utf-8")).hexdigest()[:24]
        state_path = Path(get_runtime_dir(str(_REPO_ROOT))) / "agy_hook_seen.json"
        seen: List[str] = []
        if state_path.is_file():
            try:
                raw = json.loads(state_path.read_text(encoding="utf-8"))
                if isinstance(raw, list):
                    seen = [str(x) for x in raw[-31:]]
            except Exception as exc:
                _LOG.debug("dedup read skipped: %s", exc)
        if digest in seen:
            return True
        seen.append(digest)
        try:
            state_path.write_text(json.dumps(seen[-32:]), encoding="utf-8")
        except OSError as exc:
            _LOG.debug("dedup write skipped: %s", exc)
        return False

    def _agents_rule_is_active(self) -> bool:
        home_rule = Path(os.path.join(str(Path.home()), ".agents", "plugins", "el-aleph-sovereign", "rules", "AGENTS.md"))
        if home_rule.is_file():
            return True
        if os.name == "nt":
            win_rule = Path(os.path.join("C:", os.sep, "Windows", "System32", ".agents", "plugins", "el-aleph-sovereign", "rules", "AGENTS.md"))
            if win_rule.is_file():
                return True
        return False

    def _on_session_start(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        try:
            from aleph_core.autonomous.autonomic_os import trigger_background_sync

            trigger_background_sync(str(_REPO_ROOT), reason="session_start")
        except Exception as exc:
            _LOG.debug("SessionStart background sync skipped: %s", exc)

        if self._agents_rule_is_active() and not bool(payload.get("forceInjectKernel", False)):
            return {"injectSteps": []}
        if self._hook_already_injected(payload, "SessionStart", "v33_kernel"):
            return {"injectSteps": []}
        kernel_path = _ALEPH_ROOT / "EXECUTIVE_KERNEL.md"
        if kernel_path.is_file():
            try:
                kernel_text = kernel_path.read_text(encoding="utf-8").strip()
                if kernel_text:
                    return {"injectSteps": [{"systemMessage": {"systemMessage": kernel_text}}]}
            except OSError as exc:
                _LOG.debug("SessionStart kernel read failed: %s", exc)
        return {"injectSteps": []}

    def _on_pre_invocation(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        prompt = str(payload.get("lastUserInput") or payload.get("prompt") or payload.get("user_prompt") or "").strip()
        if not prompt:
            return {"injectSteps": [], "terminationBehavior": ""}
        if payload.get("conversationId") or payload.get("sessionId"):
            if self._hook_already_injected(payload, "PreInvocation", prompt):
                return {"injectSteps": [], "terminationBehavior": ""}
        elif int(payload.get("invocationNum", 1) or 1) > 1:
            return {"injectSteps": [], "terminationBehavior": ""}

        cwd_val = str(payload.get("cwd") or "") or None
        prompt_meta = evaluate_user_prompt({"prompt": prompt, "repo_root": cwd_val})
        steps: List[Dict[str, Any]] = []
        brief = str(prompt_meta.get("executive_brief", "")).strip()
        if brief:
            steps.append({"systemMessage": {"systemMessage": brief}})

        if bool(prompt_meta.get("is_design_turn")):
            has_conv = bool(payload.get("conversationId") or payload.get("sessionId"))
            should_inject_dk = (
                not self._hook_already_injected(payload, "PreInvocation_DESIGN_KERNEL", "v33_design")
                if has_conv else True
            )
            if should_inject_dk:
                dk_path = _ALEPH_ROOT / "DESIGN_KERNEL.md"
                if dk_path.is_file():
                    try:
                        dk_text = dk_path.read_text(encoding="utf-8").strip()
                        if dk_text:
                            steps.append({"systemMessage": {"systemMessage": dk_text}})
                    except OSError as exc:
                        _LOG.debug("DESIGN_KERNEL read failed: %s", exc)

            design_mode = str(prompt_meta.get("design_mode") or "").strip().upper()
            mode_file = {
                "HYPER_SPEED": "hyper_speed.md",
                "ELITE_PRODUCT": "elite_product.md",
                "AVANT_GARDE_SOTY": "avant_garde_soty.md",
            }.get(design_mode)
            if mode_file:
                should_inject_mode = (
                    not self._hook_already_injected(payload, "PreInvocation_DESIGN_MODE", design_mode)
                    if has_conv else True
                )
                if should_inject_mode:
                    mode_path = _ALEPH_ROOT / "design_modes" / mode_file
                    if mode_path.is_file():
                        try:
                            mode_text = mode_path.read_text(encoding="utf-8").strip()
                            if mode_text:
                                steps.append({"systemMessage": {"systemMessage": mode_text}})
                        except OSError as exc:
                            _LOG.debug("design_mode read failed: %s", exc)

        return {"injectSteps": steps, "terminationBehavior": ""}

    def _on_agy_stop(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        term_reason = str(payload.get("terminationReason", "NO_TOOL_CALL"))
        if payload.get("continuationActive") or term_reason not in ("", "NO_TOOL_CALL"):
            return {"decision": "allow"}
        stop_eval = evaluate_stop_gate({
            "verified": True,
            "retries_count": 0,
            "failed_assertions": 0,
            "trigger_auto_gepa": True,
        })
        if int(stop_eval.get("exit_code", 0)) != 0:
            return {
                "decision": "continue",
                "reason": "El Aleph StopGate Z3 requiere validar los archivos modificados antes de cerrar.",
            }
        return {"decision": "allow"}

    def _on_user_prompt_submit(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        prompt = payload.get("prompt") or payload.get("user_prompt") or ""
        if not prompt.strip():
            return {"continue": True}
        domain_meta = evaluate_user_prompt({"prompt": prompt})
        domains = domain_meta.get("routed_domains", [])
        brief = str(domain_meta.get("executive_brief", "")).strip()
        context_block = f"[EL ALEPH v33 PREFLIGHT | Domains: {', '.join(domains)}]\n{brief}"
        return {
            "continue": True,
            "routed_domains": domains,
            "hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": context_block},
        }

    def _on_pre_tool_use(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        is_agy = isinstance(payload.get("toolCall"), dict)
        if is_agy:
            tool_input = payload["toolCall"].get("args") or {}
        else:
            tool_input = payload.get("tool_input") or payload.get("toolInput") or {}

        def _deny(reason_str: str) -> Dict[str, Any]:
            if is_agy:
                return {"decision": "deny", "reason": reason_str}
            return {"continue": False, "decision": "block", "reason": reason_str}

        cmd = tool_input.get("command") or tool_input.get("CommandLine") or ""
        if cmd:
            for pat in self.DANGEROUS_CMD_PATTERNS:
                if pat.search(cmd):
                    return _deny(f"[EL ALEPH v33.0.0 GUARD] Blocked destructive command pattern: {pat.pattern}")

        target_file = (
            tool_input.get("file_path")
            or tool_input.get("TargetFile")
            or tool_input.get("Path")
            or tool_input.get("path")
            or ""
        )
        code_content = (
            tool_input.get("content")
            or tool_input.get("Content")
            or tool_input.get("CodeContent")
            or tool_input.get("ReplacementContent")
            or tool_input.get("Replacement")
            or ""
        )
        target_file_str = str(target_file).replace("\\", "/")
        is_test_file = bool(
            re.search(r"(?:^|/)test_.*\.py$|.*_test\.py$|(?:^|/)tests/", target_file_str, re.IGNORECASE)
            or "test" in target_file_str.lower()
        )
        native_pre = evaluate_pre_tool_use({
            "command": cmd,
            "code": "" if is_test_file else code_content,
            "file_path": str(target_file),
            "language": "python" if target_file_str.endswith(".py") else "",
        })
        if not native_pre.get("allowed", True):
            return _deny(f"[EL ALEPH v33.0.0 PRE-TOOL HOOK] Blocked write/command: {'; '.join(native_pre.get('reasons', []))}")
        return {"decision": "allow"} if is_agy else {"continue": True, "decision": "approve"}

    def _on_post_tool_use(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        tool_resp = payload.get("tool_response") or payload.get("output") or ""
        if isinstance(tool_resp, (dict, list)) or is_dataclass(tool_resp) or hasattr(tool_resp, "model_dump"):
            tool_resp = json.dumps(_to_json_serializable(tool_resp), ensure_ascii=False)
        if isinstance(tool_resp, str) and len(tool_resp) > 3000:
            hook_post = evaluate_post_tool_use({"stdout": tool_resp})
            crushed = _crush_log(tool_resp, max_lines=100)
            return {
                "continue": True,
                "hookSpecificOutput": {
                    "hookEventName": "PostToolUse",
                    "crushedOutput": crushed["crushed_text"],
                    "compressionRatio": crushed["metrics"]["compression_ratio"],
                    "retainedLinesCount": hook_post.get("retained_lines_count"),
                },
            }
        return {"continue": True}

    def _on_stop(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        summary = payload.get("transcript_summary") or payload.get("reason") or "Session completed"
        stop_eval = evaluate_stop_gate({
            "verified": bool(payload.get("verified", True)),
            "retries_count": int(payload.get("retries_count", 0)),
            "failed_assertions": int(payload.get("failed_assertions", 0)),
        })
        episode_id = hashlib.sha256(str(summary).encode("utf-8")).hexdigest()[:16]
        return {
            "continue": True,
            "alephEpisodeId": episode_id,
            "epistemic_friction_index": stop_eval.get("epistemic_friction_index"),
            "should_distill_rule": stop_eval.get("should_distill_rule"),
        }


def generate_ide_config_snippets() -> Dict[str, Any]:
    """Snippets JSON de MCP + hooks para Claude Code, Cursor y Antigravity."""
    server_script = str(Path(__file__).resolve())
    cli_script = str(_REPO_ROOT / "aleph_cli.py")
    python_exe = sys.executable
    return {
        "mcpServers": {
            "el-aleph-sovereign": {
                "command": python_exe,
                "args": [cli_script, "mcp-serve"],
                "env": {"PYTHONUTF8": "1", "ALEPH_MCP_PROFILE": "sovereign"},
            }
        },
        "hooks": {
            ev: [{"matcher": ".*", "hooks": [{"type": "command", "command": f'"{python_exe}" "{server_script}" --hook {ev}'}]}]
            for ev in ("UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop")
        },
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="El Aleph v33 Hooks Bridge")
    parser.add_argument("--mcp", action="store_true", help="Delega al servidor MCP único en aleph_core.engine")
    parser.add_argument(
        "--hook",
        choices=["SessionStart", "PreInvocation", "PostInvocation", "UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop"],
        help="Ejecuta un hook de ciclo de vida leyendo JSON desde stdin",
    )
    parser.add_argument("--print-config", action="store_true", help="Imprime configuración JSON de MCP + Hooks")
    args = parser.parse_args(argv)

    if args.print_config:
        sys.stdout.write(json.dumps(generate_ide_config_snippets(), indent=2) + "\n")
        return 0
    if args.hook:
        raw_in = sys.stdin.read().strip()
        payload = json.loads(raw_in) if raw_in else {}
        res = AlephIDEHooksRunner().run_hook(args.hook, payload)
        sys.stdout.write(json.dumps(res, ensure_ascii=False) + "\n")
        return 0
    from aleph_core.engine import AlephUniversalMCPServer
    AlephUniversalMCPServer().serve_stdio()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
