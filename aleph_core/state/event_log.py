"""Event Log externo encadenado SHA-256 (Anthropic), Cold Adversarial Reviewer y Exportador RL/SFT."""
from __future__ import annotations

from dataclasses import dataclass
import datetime as _dt
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import threading
from typing import Any, Callable, Dict, List, Optional

from aleph_core.config import get_runtime_dir
from aleph_core.router.rlm_offloader import mask_stale_observations

_LOG = logging.getLogger(__name__)

VALID_EVENT_TYPES = frozenset({
    "SESSION_START",
    "USER_INPUT",
    "ACTION_PROPOSED",
    "TOOL_RESULT",
    "VERIFY_PROOF",
    "CHECKPOINT",
    "CRASH",
    "WAKE",
    "SESSION_END",
})

_BEARER_RE = re.compile(r"Authorization:\s*Bearer\s+[A-Za-z0-9._\-+/=]{12,}", re.IGNORECASE)
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\b")
_API_KEY_RE = re.compile(
    r"\b(?:sk-[A-Za-z0-9_\-]{16,}|AIza[0-9A-Za-z_\-]{25,}|ghp_[0-9A-Za-z]{20,}|gho_[0-9A-Za-z]{20,}|AKIA[0-9A-Z]{16})\b"
)
_KV_SECRET_RE = re.compile(
    r"(?i)\b(api[_-]?key|secret[_-]?token|password|client[_-]?secret|auth0[_-]?token|private[_-]?key)"
    r"(\s*[:=]\s*)(?:([\"'])([^\s\"',;}{]{8,})\3|([^\s\"',;}{]{8,}))"
)

_ASSERT_RE = re.compile(r"\bassert\b|assertEqual|assertTrue|assertRaises")
_SKIP_RE = re.compile(r"@unittest\.skip|@pytest\.mark\.skip|pytest\.skip\(|unittest\.SkipTest")
_TRIVIAL_PASS_RE = re.compile(r"^\s*(?:pass|return\s+True)\s*$")
_SILENT_EXCEPT_RE = re.compile(r"(?:^|\n)\s*except\s*:(?:[^\n]*)?|(?:^|\n)\s*except\s+[^:\n]+:\s*(?:#[^\n]*)?(?:\n\s*|\s+)pass\b")


class EventChainTamperedError(RuntimeError):
    """Error crítico lanzado cuando la cadena SHA-256 de un ExternalEventLog fue alterada."""


def redact_secrets_text(text: str) -> str:
    """Redacta tokens Bearer, JWTs, API keys y asignaciones de secretos hacia `[REDACTED_SECRET]`."""
    out = str(text or "")
    out = _BEARER_RE.sub("Authorization: Bearer [REDACTED_SECRET]", out)
    out = _JWT_RE.sub("[REDACTED_SECRET]", out)
    out = _API_KEY_RE.sub("[REDACTED_SECRET]", out)
    out = _KV_SECRET_RE.sub(
        lambda m: f"{m.group(1)}{m.group(2)}{m.group(3) or ''}[REDACTED_SECRET]{m.group(3) or ''}",
        out,
    )
    return out


def redact_secrets_obj(obj: Any) -> Any:
    """Aplica redacción determinista de secretos recursivamente sobre estructuras JSON."""
    if isinstance(obj, str):
        return redact_secrets_text(obj)
    if isinstance(obj, list):
        return [redact_secrets_obj(item) for item in obj]
    if isinstance(obj, tuple):
        return [redact_secrets_obj(item) for item in obj]
    if isinstance(obj, dict):
        return {str(k): redact_secrets_obj(v) for k, v in obj.items()}
    return obj


def _compute_event_sha256(
    seq: int,
    session_id: str,
    timestamp_utc: str,
    event_type: str,
    payload: Dict[str, Any],
    prev_sha256: str,
) -> str:
    body = json.dumps(
        {
            "seq": seq,
            "session_id": session_id,
            "timestamp_utc": timestamp_utc,
            "event_type": event_type,
            "payload": payload,
            "prev_sha256": prev_sha256,
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(body).hexdigest()


class ExternalEventLog:
    """Registro JSONL externo encadenado por SHA-256 con recuperación ante caídas y exportación RL."""

    def __init__(self, logs_root: Optional[str] = None):
        root = logs_root if logs_root else os.path.join(get_runtime_dir(), "event_logs")
        self.logs_root = Path(root).resolve()
        self.logs_root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    def _session_file(self, session_id: str) -> Path:
        clean_sid = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(session_id or "")).strip("._") or "session"
        return (self.logs_root / f"{clean_sid}.jsonl").resolve()

    def emit_event(self, session_id: str, event_type: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Sanitiza secretos, encadena SHA-256 y anexa atómicamente el evento al JSONL."""
        if event_type not in VALID_EVENT_TYPES:
            raise ValueError(f"Invalid event_type '{event_type}'; expected one of {sorted(VALID_EVENT_TYPES)}")
        clean_payload = redact_secrets_obj(payload if isinstance(payload, dict) else {"value": payload})

        with self._lock:
            log_file = self._session_file(session_id)
            log_file.parent.mkdir(parents=True, exist_ok=True)
            seq = 1
            prev_sha = "GENESIS"
            if log_file.is_file():
                lines = [ln for ln in log_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
                if lines:
                    last_ev = json.loads(lines[-1])
                    seq = int(last_ev["seq"]) + 1
                    prev_sha = str(last_ev["event_sha256"])

            ts = _dt.datetime.now(_dt.timezone.utc).isoformat()
            ev_sha = _compute_event_sha256(seq, session_id, ts, event_type, clean_payload, prev_sha)
            record: Dict[str, Any] = {
                "seq": seq,
                "session_id": session_id,
                "timestamp_utc": ts,
                "event_type": event_type,
                "payload": clean_payload,
                "prev_sha256": prev_sha,
                "event_sha256": ev_sha,
            }
            line_bytes = (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8")
            with open(log_file, "ab") as fh:
                fh.write(line_bytes)
                fh.flush()
                os.fsync(fh.fileno())
            return record

    def get_session_events(self, session_id: str, after_seq: int = 0) -> List[Dict[str, Any]]:
        """Lee eventos con seq > after_seq en orden cronológico."""
        with self._lock:
            log_file = self._session_file(session_id)
            if not log_file.is_file():
                return []
            events: List[Dict[str, Any]] = []
            for raw in log_file.read_text(encoding="utf-8").splitlines():
                st = raw.strip()
                if not st:
                    continue
                ev = json.loads(st)
                if int(ev.get("seq", 0)) > after_seq:
                    events.append(ev)
            return events

    def verify_chain(self, session_id: str) -> Dict[str, Any]:
        """Verifica secuencia, enlaces prev_sha256 y hashes event_sha256 línea a línea."""
        with self._lock:
            log_file = self._session_file(session_id)
            if not log_file.is_file():
                return {
                    "valid": False,
                    "session_id": session_id,
                    "events_checked": 0,
                    "broken_at_seq": 1,
                    "reason": "SESSION_LOG_MISSING",
                }
            lines = [ln.strip() for ln in log_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
            expected_seq = 1
            expected_prev = "GENESIS"
            last_sha: Optional[str] = None
            for idx, line in enumerate(lines, start=1):
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError as exc:
                    return {
                        "valid": False,
                        "session_id": session_id,
                        "events_checked": idx - 1,
                        "broken_at_seq": expected_seq,
                        "reason": f"INVALID_JSON:{exc}",
                    }
                if int(ev.get("seq", -1)) != expected_seq:
                    return {
                        "valid": False,
                        "session_id": session_id,
                        "events_checked": idx - 1,
                        "broken_at_seq": expected_seq,
                        "reason": f"SEQ_MISMATCH:got={ev.get('seq')}",
                    }
                if str(ev.get("prev_sha256")) != expected_prev:
                    return {
                        "valid": False,
                        "session_id": session_id,
                        "events_checked": idx - 1,
                        "broken_at_seq": expected_seq,
                        "reason": "PREV_SHA256_MISMATCH",
                    }
                recomputed = _compute_event_sha256(
                    int(ev["seq"]),
                    str(ev["session_id"]),
                    str(ev["timestamp_utc"]),
                    str(ev["event_type"]),
                    ev.get("payload") or {},
                    str(ev["prev_sha256"]),
                )
                if str(ev.get("event_sha256")) != recomputed:
                    return {
                        "valid": False,
                        "session_id": session_id,
                        "events_checked": idx - 1,
                        "broken_at_seq": expected_seq,
                        "reason": "EVENT_SHA256_MISMATCH",
                    }
                last_sha = recomputed
                expected_prev = recomputed
                expected_seq += 1

            return {
                "valid": True,
                "session_id": session_id,
                "events_checked": len(lines),
                "head_sha256": last_sha,
                "broken_at_seq": None,
                "reason": None,
            }

    def wake_session(
        self,
        session_id: str,
        new_worker_id: str,
        keep_recent_obs: int = 4,
    ) -> Dict[str, Any]:
        """Reanuda una sesión tras verificar cadena SHA-256, restaurando checkpoint y masking de observaciones."""
        chain = self.verify_chain(session_id)
        if not chain["valid"]:
            raise EventChainTamperedError(
                f"Tampered event log at seq {chain['broken_at_seq']}: {chain['reason']}"
            )
        events = self.get_session_events(session_id)
        last_seq = int(events[-1]["seq"]) if events else 0

        checkpoint_seq = 0
        checkpoint_state: Dict[str, Any] = {}
        for ev in events:
            if ev["event_type"] == "CHECKPOINT":
                checkpoint_seq = int(ev["seq"])
                checkpoint_state = dict(ev.get("payload") or {})

        pending_map: Dict[str, Dict[str, Any]] = {}
        last_crash: Optional[Dict[str, Any]] = None
        turns: List[Dict[str, Any]] = []
        turn_idx = 0
        pending_action_for_turn: Optional[Dict[str, Any]] = None

        for ev in events:
            etype = ev["event_type"]
            seq = int(ev["seq"])
            pay = ev.get("payload") or {}
            if etype == "ACTION_PROPOSED":
                pending_action_for_turn = pay
                if seq > checkpoint_seq:
                    aid = str(pay.get("action_id") or pay.get("tool_name") or f"seq-{seq}")
                    pending_map[aid] = pay
            elif etype == "TOOL_RESULT":
                if seq > checkpoint_seq:
                    aid = str(pay.get("action_id") or pay.get("tool_name") or "")
                    if aid and aid in pending_map:
                        pending_map.pop(aid, None)
                    elif pending_map and not aid:
                        first_key = next(iter(pending_map))
                        pending_map.pop(first_key, None)
                turn_idx += 1
                turns.append({
                    "seq": turn_idx,
                    "role": "tool",
                    "action": (pending_action_for_turn or {}).get("action") or pay.get("tool_name") or "tool",
                    "tool_name": pay.get("tool_name") or (pending_action_for_turn or {}).get("tool_name") or "",
                    "status": pay.get("status", "OK"),
                    "observation": str(pay.get("output") or pay.get("observation") or json.dumps(pay, ensure_ascii=False)),
                    "workspace_id": pay.get("workspace_id"),
                })
                pending_action_for_turn = None
            elif etype == "CRASH" and seq > checkpoint_seq:
                last_crash = dict(pay, seq=seq)

        masked_turns, masking_stats = mask_stale_observations(turns, keep_recent=keep_recent_obs)
        wake_ev = self.emit_event(
            session_id,
            "WAKE",
            {
                "new_worker_id": new_worker_id,
                "resumed_from_seq": last_seq,
                "checkpoint_seq": checkpoint_seq,
            },
        )
        return {
            "session_id": session_id,
            "new_worker_id": new_worker_id,
            "chain_valid": True,
            "resumed_from_seq": last_seq,
            "checkpoint_state": checkpoint_state,
            "completed_steps": list(checkpoint_state.get("completed_steps") or []),
            "pending_actions": list(pending_map.values()),
            "last_crash": last_crash,
            "masked_turns": masked_turns,
            "masking_stats": masking_stats,
            "wake_event_sha256": wake_ev["event_sha256"],
        }

    def export_rl_trajectories(
        self,
        output_jsonl: str,
        session_ids: Optional[List[str]] = None,
        only_verified: bool = True,
    ) -> Dict[str, Any]:
        """Exporta trayectorias verificadas y pares contrastivos chosen/rejected listos para SFT/DPO/GRPO."""
        target_ids = list(session_ids) if session_ids is not None else sorted(
            p.stem for p in self.logs_root.glob("*.jsonl")
        )
        records: List[Dict[str, Any]] = []
        for sid in target_ids:
            chain = self.verify_chain(sid)
            if not chain["valid"]:
                _LOG.warning("Skipping tampered session %s in RL export: %s", sid, chain["reason"])
                continue
            events = self.get_session_events(sid)
            if not events:
                continue

            prompt_txt = ""
            trajectory: List[Dict[str, Any]] = []
            verify_events: List[Dict[str, Any]] = []
            rejected_pay: Optional[Dict[str, Any]] = None
            chosen_pay: Optional[Dict[str, Any]] = None

            for ev in events:
                et = ev["event_type"]
                pay = ev.get("payload") or {}
                if et == "USER_INPUT" and not prompt_txt:
                    prompt_txt = str(pay.get("prompt") or pay.get("text") or "")
                elif et == "SESSION_START" and not prompt_txt:
                    prompt_txt = str(pay.get("goal") or "")
                if et in ("ACTION_PROPOSED", "TOOL_RESULT"):
                    trajectory.append({"seq": ev["seq"], "event_type": et, "payload": pay})
                elif et == "VERIFY_PROOF":
                    verify_events.append(pay)
                    if pay.get("passed") is True:
                        chosen_pay = dict(pay, seq=ev["seq"])
                    elif pay.get("passed") is False:
                        rejected_pay = dict(pay, seq=ev["seq"], kind="FAILED_VERIFY")
                elif et == "CRASH":
                    rejected_pay = dict(pay, seq=ev["seq"], kind="CRASH")

            has_passing_proof = any(v.get("passed") is True for v in verify_events)
            if only_verified and not has_passing_proof:
                continue

            rec = redact_secrets_obj({
                "session_id": sid,
                "prompt": prompt_txt,
                "trajectory": trajectory,
                "verify_proofs": verify_events,
                "chosen": chosen_pay,
                "rejected": rejected_pay,
                "head_sha256": chain["head_sha256"],
            })
            records.append(rec)

        out = Path(output_jsonl).resolve()
        out.parent.mkdir(parents=True, exist_ok=True)
        raw_out = ("\n".join(json.dumps(r, ensure_ascii=False) for r in records) + ("\n" if records else "")).encode("utf-8")
        tmp = out.with_name(f".{out.name}.{os.getpid()}.tmp")
        with open(tmp, "wb") as fh:
            fh.write(raw_out)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, out)
        return {
            "exported_records": len(records),
            "output_path": str(out),
            "sha256": hashlib.sha256(raw_out).hexdigest(),
        }


@dataclass(frozen=True)
class ReviewPacket:
    spec_text: str
    git_diff: str
    proof_of_work_logs: Dict[str, Any]
    changed_files: List[str]


class ColdContextAdversarialReviewer:
    """Revisor adversarial aislado que audita solo spec + git_diff + PoW sin historial ni CoT."""

    def review(
        self,
        packet: ReviewPacket,
        llm_judge_fn: Optional[Callable[[ReviewPacket], Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        blocking: List[str] = []
        advisory: List[str] = []
        checks_run: List[str] = []

        pow_logs = packet.proof_of_work_logs or {}
        checks_run.append("proof_of_work")
        if pow_logs.get("tests_exit_code") != 0 or int(pow_logs.get("tests_run", 0)) <= 0:
            blocking.append("PROOF_OF_WORK_MISSING: tests_exit_code != 0 or tests_run <= 0")

        checks_run.append("git_gate_z3")
        if pow_logs.get("git_gate_safe") is not True:
            blocking.append("GIT_GATE_UNSAFE: git_gate_safe must be True")

        checks_run.append("spec_vs_diff_nonempty")
        if not packet.git_diff.strip() and packet.spec_text.strip():
            blocking.append("EMPTY_DIFF: spec_text provided without git_diff changes")

        checks_run.append("test_weakening_detector")
        current_file = ""
        per_file_stats: Dict[str, Dict[str, Any]] = {}

        def _ensure_file(f: str) -> Dict[str, Any]:
            if f not in per_file_stats:
                per_file_stats[f] = {
                    "added": [],
                    "removed": [],
                    "removed_asserts": 0,
                    "added_asserts": 0,
                    "skip_added": False,
                    "trivial_pass_added": False,
                }
            return per_file_stats[f]

        for line in packet.git_diff.splitlines():
            if line.startswith("diff --git "):
                parts = line.split(" b/", 1)
                current_file = parts[1].strip() if len(parts) == 2 else ""
                continue
            if line.startswith("+++ "):
                raw_f = line[4:].strip()
                if raw_f.startswith("b/"):
                    current_file = raw_f[2:]
                elif raw_f != "/dev/null":
                    current_file = raw_f
                continue
            if line.startswith("--- ") or line.startswith("@@"):
                continue

            fname = current_file or (packet.changed_files[0] if len(packet.changed_files) == 1 else "")
            st = _ensure_file(fname)
            if line.startswith("+"):
                added_line = line[1:]
                st["added"].append(added_line)
                if _ASSERT_RE.search(added_line):
                    st["added_asserts"] += 1
                if _SKIP_RE.search(added_line):
                    st["skip_added"] = True
                if _TRIVIAL_PASS_RE.match(added_line):
                    st["trivial_pass_added"] = True
            elif line.startswith("-"):
                rem_line = line[1:]
                st["removed"].append(rem_line)
                if _ASSERT_RE.search(rem_line):
                    st["removed_asserts"] += 1

        from aleph_core.security.aegis_shield import AegisShield

        checks_run.extend(["silent_exceptions", "secret_leak_diff", "aegis_diff", "ponytail_yagni"])
        net_prod_added = 0
        pass_stub_re = re.compile(r"^\s*class\s+[A-Za-z_][A-Za-z0-9_]*[^:]*:\s*\n\s+pass\s*(?:#.*)?$", re.MULTILINE)
        has_pass_class = False
        for fname, st in per_file_stats.items():
            norm_f = fname.replace("\\", "/")
            is_test = ("test_" in Path(norm_f).name.lower()) or ("/tests/" in norm_f.lower()) or norm_f.lower().startswith("tests/")
            if is_test:
                if st["removed_asserts"] > st["added_asserts"]:
                    blocking.append(f"TEST_WEAKENING_DETECTED: net assertions removed in test file ({norm_f})")
                if st["skip_added"]:
                    blocking.append(f"TEST_WEAKENING_DETECTED: skip decorator injected ({norm_f})")
                if st["trivial_pass_added"] and st["removed_asserts"] > 0:
                    blocking.append(f"TEST_WEAKENING_DETECTED: test body trivialized ({norm_f})")
            else:
                prod_add = sum(1 for ln in st["added"] if ln.strip() and not ln.strip().startswith("#"))
                prod_rem = sum(1 for ln in st["removed"] if ln.strip() and not ln.strip().startswith("#"))
                net_prod_added += prod_add - prod_rem

            added_blob = "\n".join(st["added"])
            if added_blob:
                if _SILENT_EXCEPT_RE.search(added_blob):
                    blocking.append(f"SILENT_EXCEPTION_ADDED: bare or pass except block in {norm_f or '<diff>'}")
                if redact_secrets_text(added_blob) != added_blob:
                    blocking.append(f"HARDCODED_SECRET_IN_DIFF: unredacted secret pattern in {norm_f or '<diff>'}")
                if not is_test:
                    if pass_stub_re.search(added_blob):
                        has_pass_class = True
                    scan = AegisShield.scan_text(added_blob)
                    if not scan.safe:
                        rules = ",".join(f.rule_id for f in scan.findings[:3])
                        blocking.append(f"AEGIS_VIOLATION_IN_DIFF: {rules} in {norm_f or '<diff>'}")

        if net_prod_added > 180 or has_pass_class:
            advisory.append(
                f"PONYTAIL_YAGNI_ADVISORY: net productive additions={net_prod_added} "
                "— verify Ladder of Simplicity (reuse existing/stdlib before adding new abstractions)"
            )

        if llm_judge_fn is not None:
            checks_run.append("llm_judge_isolated")
            judge_res = llm_judge_fn(packet)
            if isinstance(judge_res, dict):
                if judge_res.get("decision") == "REQUEST_CHANGES":
                    for bf in (judge_res.get("blocking_findings") or []):
                        blocking.append(str(bf))
                for af in (judge_res.get("advisory_findings") or []):
                    advisory.append(str(af))

        decision = "APPROVE" if not blocking else "REQUEST_CHANGES"
        proof_hash = hashlib.sha256(
            json.dumps(
                {
                    "spec_sha": hashlib.sha256(packet.spec_text.encode("utf-8")).hexdigest(),
                    "diff_sha": hashlib.sha256(packet.git_diff.encode("utf-8")).hexdigest(),
                    "decision": decision,
                    "blocking_findings": blocking,
                },
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        return {
            "decision": decision,
            "blocking_findings": blocking,
            "advisory_findings": advisory,
            "proof_hash": proof_hash,
            "checks_run": checks_run,
        }
