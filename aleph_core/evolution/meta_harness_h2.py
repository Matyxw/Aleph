"""Cerebro Meta-Evolutivo El Aleph H: Google Harness (8 superficies) + Stanford Meta-Harness + Pass^3 + ECC Instincts + Sakana Islands + OpenClaw Heartbeat."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import datetime as _dt
import difflib
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import sqlite3
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple
import urllib.error
import urllib.request
import uuid

from aleph_core.config import get_runtime_dir
from aleph_core.router.dispatcher import estimate_bpe_tokens
from aleph_core.security.immutable_boundary import (
    CapabilityScope,
    assert_mutable_surface,
    assert_no_privilege_escalation,
    canonicalize_repo_path,
    compute_boundary_manifest,
    guarded_atomic_write,
    verify_boundary_integrity,
)
from aleph_core.state.event_log import (
    ColdContextAdversarialReviewer,
    ReviewPacket,
    redact_secrets_obj,
    redact_secrets_text,
)

_LOG = logging.getLogger(__name__)

EDITABLE_HARNESS_SURFACES: Dict[str, Tuple[str, ...]] = {
    "system_prompt": (".aleph/EXECUTIVE_KERNEL.md",),
    "guardrails": (".aleph/rules/CANONICAL_RULES.json",),
    "memory": (".aleph/wiki/index.md", ".aleph/wiki/"),
    "skills": (".aleph/design_modes/",),
    "tool_guidance": (".aleph/DESIGN_KERNEL.md",),
    "scripts": ("aleph_core/evolution/",),
    "subagents": (".aleph/gemini4_models.json",),
    "middleware_plugins": (".aleph/hooks/post_tool_use.py", ".aleph/hooks/stop_gate.py"),
}

_KERNEL_BPE_CAPS: Dict[str, int] = {
    ".aleph/EXECUTIVE_KERNEL.md": 250,
    ".aleph/DESIGN_KERNEL.md": 260,
    ".aleph/HEARTBEAT.md": 200,
}


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with open(tmp, "wb") as fh:
        fh.write(text.encode("utf-8"))
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


@dataclass
class SurfaceEdit:
    surface: str
    relpath: str
    new_content: str
    rationale: str
    evidence_refs: Tuple[str, ...] = ()


class HarnessManifest8:
    """Validador modular de las 8 superficies editables del harness con tope <= 2 superficies/ciclo."""

    @classmethod
    def validate_edit_plan(
        cls,
        edits: List[SurfaceEdit],
        repo_root: str,
        max_surfaces: int = 2,
        extra_protected: Optional[Iterable[str]] = None,
    ) -> Dict[str, Any]:
        if not edits:
            raise ValueError("Edit plan cannot be empty")

        for edit in edits:
            if edit.surface not in EDITABLE_HARNESS_SURFACES:
                raise ValueError(f"Unknown harness surface: {edit.surface}")

        unique_surfaces = {e.surface for e in edits}
        if len(unique_surfaces) > max_surfaces:
            raise ValueError(f"Modular evolution cap exceeded: max {max_surfaces} surfaces per cycle (got {len(unique_surfaces)})")

        from aleph_core.security.aegis_shield import AegisShield

        for edit in edits:
            assert_mutable_surface(edit.relpath, repo_root, extra_protected=extra_protected)
            _, rel_posix = canonicalize_repo_path(edit.relpath, repo_root)
            rel_low = rel_posix.lower()
            allowed_prefixes = [p.lower() for p in EDITABLE_HARNESS_SURFACES[edit.surface]]
            matched = any(
                rel_low.startswith(pref) if pref.endswith("/") else (rel_low == pref)
                for pref in allowed_prefixes
            )
            if not matched:
                raise ValueError(f"Surface '{edit.surface}' does not allow relpath '{rel_posix}'")

            scan = AegisShield.scan_text(edit.new_content)
            if not scan.safe:
                rules = ", ".join(f.rule_id for f in scan.findings[:3])
                raise PermissionError(f"AegisShield blocked harness edit on {rel_posix}: {rules}")

            cap = _KERNEL_BPE_CAPS.get(rel_posix)
            if cap is None and rel_posix.startswith(".aleph/design_modes/") and rel_posix.endswith(".md"):
                cap = 260
            if cap is not None:
                tokens = estimate_bpe_tokens(edit.new_content)
                if tokens > cap:
                    raise ValueError(f"BPE budget exceeded on {rel_posix}: {tokens} > {cap}")

        return {
            "valid": True,
            "surfaces_touched": sorted(unique_surfaces),
            "files_count": len(edits),
        }


class MetaHarnessTraceStore:
    """Almacén crudo estilo Stanford Meta-Harness sin compresión con pérdida, buscable vía regex."""

    _ARTIFACT_NAMES = ("harness_diff.patch", "raw_trajectory.jsonl", "tool_errors.log", "metrics.json")

    def __init__(self, store_root: Optional[str] = None):
        root = store_root if store_root else os.path.join(get_runtime_dir(), "meta_harness_store")
        self.store_root = Path(root).resolve()
        self.store_root.mkdir(parents=True, exist_ok=True)

    def _safe_seg(self, value: str) -> str:
        clean = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(value or "")).strip("._")
        return clean or "default"

    def _cand_dir(self, run_id: str, cand_id: str) -> Path:
        return (self.store_root / self._safe_seg(run_id) / self._safe_seg(cand_id)).resolve()

    def save_candidate_trace(
        self,
        run_id: str,
        cand_id: str,
        harness_diff: str,
        raw_trajectory: Any,
        tool_errors: Any,
        metrics: Dict[str, Any],
    ) -> Dict[str, str]:
        """Persiste los 4 artefactos crudos redactando secretos sin resumir trazas."""
        cdir = self._cand_dir(run_id, cand_id)
        cdir.mkdir(parents=True, exist_ok=True)

        diff_txt = redact_secrets_text(str(harness_diff or ""))
        if isinstance(raw_trajectory, list):
            traj_txt = "\n".join(json.dumps(redact_secrets_obj(ev), ensure_ascii=False) for ev in raw_trajectory)
            if traj_txt:
                traj_txt += "\n"
        else:
            traj_txt = redact_secrets_text(str(raw_trajectory or ""))

        if isinstance(tool_errors, list):
            err_txt = "\n".join(redact_secrets_text(str(item)) for item in tool_errors)
            if err_txt:
                err_txt += "\n"
        else:
            err_txt = redact_secrets_text(str(tool_errors or ""))

        metrics_txt = json.dumps(redact_secrets_obj(metrics or {}), indent=2, ensure_ascii=False) + "\n"

        payloads = {
            "harness_diff.patch": diff_txt,
            "raw_trajectory.jsonl": traj_txt,
            "tool_errors.log": err_txt,
            "metrics.json": metrics_txt,
        }
        paths: Dict[str, str] = {}
        for fname, txt in payloads.items():
            fp = cdir / fname
            _atomic_write_text(fp, txt)
            paths[fname] = str(fp)
        return paths

    def search_raw_traces(
        self,
        pattern: str,
        run_id: Optional[str] = None,
        max_hits: int = 30,
    ) -> List[Dict[str, Any]]:
        """Busca expresiones regulares sobre los 4 artefactos crudos en `store_root`."""
        rx = re.compile(pattern)
        limit = max(1, int(max_hits))
        run_dirs = (
            [(self.store_root / self._safe_seg(run_id)).resolve()]
            if run_id
            else sorted(d for d in self.store_root.iterdir() if d.is_dir())
        )
        hits: List[Dict[str, Any]] = []
        for rdir in run_dirs:
            if not rdir.is_dir():
                continue
            r_name = rdir.name
            for cdir in sorted(d for d in rdir.iterdir() if d.is_dir()):
                c_name = cdir.name
                for aname in self._ARTIFACT_NAMES:
                    fp = cdir / aname
                    if not fp.is_file():
                        continue
                    for idx, line in enumerate(fp.read_text(encoding="utf-8", errors="replace").splitlines(), start=1):
                        if rx.search(line):
                            hits.append({
                                "run_id": r_name,
                                "cand_id": c_name,
                                "file": aname,
                                "line_no": idx,
                                "line_text": line[:400],
                                "ref": f"{r_name}/{c_name}/{aname}:{idx}",
                            })
                            if len(hits) >= limit:
                                return hits
        return hits

    def read_candidate_bundle(self, run_id: str, cand_id: str) -> Dict[str, Any]:
        """Lee completos los 4 artefactos del candidato sin pérdida."""
        cdir = self._cand_dir(run_id, cand_id)
        if not cdir.is_dir():
            raise FileNotFoundError(f"Candidate trace bundle missing: {run_id}/{cand_id}")
        metrics_raw = (cdir / "metrics.json").read_text(encoding="utf-8") if (cdir / "metrics.json").is_file() else "{}"
        traj_raw = (cdir / "raw_trajectory.jsonl").read_text(encoding="utf-8") if (cdir / "raw_trajectory.jsonl").is_file() else ""
        return {
            "run_id": run_id,
            "cand_id": cand_id,
            "harness_diff": (cdir / "harness_diff.patch").read_text(encoding="utf-8") if (cdir / "harness_diff.patch").is_file() else "",
            "raw_trajectory": [json.loads(ln) for ln in traj_raw.splitlines() if ln.strip()],
            "tool_errors": (cdir / "tool_errors.log").read_text(encoding="utf-8") if (cdir / "tool_errors.log").is_file() else "",
            "metrics": json.loads(metrics_raw),
        }

    def verify_evidence_refs(self, evidence_refs: Iterable[str]) -> bool:
        """Verifica que cada ref `<run_id>/<cand_id>/<file>(:line)?` apunte a un archivo existente dentro del store."""
        refs = list(evidence_refs)
        if not refs:
            return False
        store_real = os.path.normcase(os.path.realpath(str(self.store_root)))
        for ref in refs:
            base_ref = str(ref).split(":", 1)[0].strip().lstrip("/")
            if not base_ref or ".." in Path(base_ref).parts:
                return False
            fp = (self.store_root / base_ref).resolve()
            fp_real = os.path.normcase(os.path.realpath(str(fp)))
            try:
                if os.path.commonpath([store_real, fp_real]) != store_real or not fp.is_file():
                    return False
            except ValueError:
                return False
        return True


class GraduatedInstinctRegistry:
    """Registro SQLite WAL de instintos graduados (ECC) con confianza 0.35 -> 0.80+, decaimiento y filtro AegisShield."""

    def __init__(self, db_path: Optional[str] = None):
        path = db_path if db_path else os.path.join(get_runtime_dir(), "instincts.db")
        self.db_path = Path(path).resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA synchronous = NORMAL;")
        conn.execute("PRAGMA busy_timeout = 5000;")
        return conn

    def _init_schema(self) -> None:
        conn = self._connect()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS instincts (
                    instinct_id TEXT PRIMARY KEY,
                    pattern_sig TEXT UNIQUE NOT NULL,
                    domain TEXT NOT NULL,
                    rule_text TEXT NOT NULL,
                    confidence REAL NOT NULL DEFAULT 0.35,
                    confirmations INTEGER NOT NULL DEFAULT 1,
                    failures INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'candidate',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    last_triggered_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_instincts_status_conf ON instincts(status, confidence DESC);
                """
            )
            conn.commit()
        finally:
            conn.close()

    def _now_iso(self, now_utc: Optional[_dt.datetime] = None) -> str:
        dt = now_utc or _dt.datetime.now(_dt.timezone.utc)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=_dt.timezone.utc)
        return dt.astimezone(_dt.timezone.utc).isoformat()

    def record_observation(
        self,
        pattern_sig: str,
        domain: str,
        rule_text: str,
        initial_confidence: float = 0.35,
        now_utc: Optional[_dt.datetime] = None,
    ) -> Dict[str, Any]:
        """Registra nueva observación en 0.35 o refuerza existente; rechaza payloads inseguros vía AegisShield."""
        from aleph_core.security.aegis_shield import AegisShield

        scan = AegisShield.scan_text(str(rule_text or ""))
        if not scan.safe:
            reasons = [f.rule_id for f in scan.findings[:3]]
            return {"status": "rejected", "blocked_by_aegis": True, "reason": f"AEGIS:{','.join(reasons)}"}

        now_iso = self._now_iso(now_utc)
        conn = self._connect()
        try:
            row = conn.execute("SELECT instinct_id FROM instincts WHERE pattern_sig = ?", (pattern_sig,)).fetchone()
            if row is not None:
                existing_id = str(row["instinct_id"])
                conn.close()
                return self.confirm_instinct(existing_id, delta=0.15, now_utc=now_utc)

            inst_id = "inst-" + hashlib.sha256(pattern_sig.encode("utf-8")).hexdigest()[:10]
            conf = round(max(0.05, min(0.79, float(initial_confidence))), 4)
            conn.execute(
                """
                INSERT INTO instincts (
                    instinct_id, pattern_sig, domain, rule_text, confidence,
                    confirmations, failures, status, created_at, updated_at, last_triggered_at
                ) VALUES (?, ?, ?, ?, ?, 1, 0, 'candidate', ?, ?, ?)
                """,
                (inst_id, pattern_sig, domain, rule_text, conf, now_iso, now_iso, now_iso),
            )
            conn.commit()
            saved = conn.execute("SELECT * FROM instincts WHERE instinct_id = ?", (inst_id,)).fetchone()
            return dict(saved) if saved else {"instinct_id": inst_id, "status": "candidate", "confidence": conf}
        finally:
            try:
                conn.close()
            except sqlite3.Error as exc:
                _LOG.debug("SQLite close note: %s", exc)

    def confirm_instinct(
        self,
        instinct_id: str,
        delta: float = 0.15,
        now_utc: Optional[_dt.datetime] = None,
    ) -> Dict[str, Any]:
        """Incrementa la confianza tras confirmación observada."""
        now_iso = self._now_iso(now_utc)
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM instincts WHERE instinct_id = ?", (instinct_id,)).fetchone()
            if row is None:
                raise KeyError(f"Instinct not found: {instinct_id}")
            new_conf = round(min(1.0, float(row["confidence"]) + float(delta)), 4)
            conn.execute(
                """
                UPDATE instincts
                SET confidence = ?, confirmations = confirmations + 1, updated_at = ?, last_triggered_at = ?
                WHERE instinct_id = ?
                """,
                (new_conf, now_iso, now_iso, instinct_id),
            )
            conn.commit()
            return dict(conn.execute("SELECT * FROM instincts WHERE instinct_id = ?", (instinct_id,)).fetchone())
        finally:
            conn.close()

    def penalize_instinct(
        self,
        instinct_id: str,
        delta: float = 0.20,
        now_utc: Optional[_dt.datetime] = None,
    ) -> Dict[str, Any]:
        """Penaliza un instinto; si cae por debajo de 0.15 pasa a `decayed`."""
        now_iso = self._now_iso(now_utc)
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM instincts WHERE instinct_id = ?", (instinct_id,)).fetchone()
            if row is None:
                raise KeyError(f"Instinct not found: {instinct_id}")
            new_conf = round(max(0.0, float(row["confidence"]) - float(delta)), 4)
            new_status = "decayed" if new_conf < 0.15 else str(row["status"])
            conn.execute(
                """
                UPDATE instincts
                SET confidence = ?, failures = failures + 1, status = ?, updated_at = ?
                WHERE instinct_id = ?
                """,
                (new_conf, new_status, now_iso, instinct_id),
            )
            conn.commit()
            return dict(conn.execute("SELECT * FROM instincts WHERE instinct_id = ?", (instinct_id,)).fetchone())
        finally:
            conn.close()

    def decay_stale_instincts(
        self,
        stale_days: int = 14,
        decay_delta: float = 0.05,
        now_utc: Optional[_dt.datetime] = None,
    ) -> List[Dict[str, Any]]:
        """Aplica decaimiento a instintos inactivos >= `stale_days`."""
        now_dt = now_utc or _dt.datetime.now(_dt.timezone.utc)
        if now_dt.tzinfo is None:
            now_dt = now_dt.replace(tzinfo=_dt.timezone.utc)
        now_iso = now_dt.isoformat()
        cutoff = now_dt - _dt.timedelta(days=int(stale_days))
        conn = self._connect()
        updated: List[Dict[str, Any]] = []
        try:
            rows = conn.execute("SELECT * FROM instincts WHERE status IN ('candidate', 'promoted')").fetchall()
            for r in rows:
                trig = _dt.datetime.fromisoformat(str(r["last_triggered_at"]))
                if trig.tzinfo is None:
                    trig = trig.replace(tzinfo=_dt.timezone.utc)
                if trig <= cutoff:
                    new_conf = round(max(0.0, float(r["confidence"]) - float(decay_delta)), 4)
                    new_status = "decayed" if new_conf < 0.15 else str(r["status"])
                    conn.execute(
                        "UPDATE instincts SET confidence = ?, status = ?, updated_at = ? WHERE instinct_id = ?",
                        (new_conf, new_status, now_iso, r["instinct_id"]),
                    )
                    updated.append(dict(conn.execute("SELECT * FROM instincts WHERE instinct_id = ?", (r["instinct_id"],)).fetchone()))
            conn.commit()
            return updated
        finally:
            conn.close()

    def promote_ready_instincts(
        self,
        threshold: float = 0.80,
        now_utc: Optional[_dt.datetime] = None,
    ) -> List[Dict[str, Any]]:
        """Promueve instintos candidatos con `confidence >= threshold` tras re-verificar AegisShield."""
        from aleph_core.security.aegis_shield import AegisShield

        now_iso = self._now_iso(now_utc)
        conn = self._connect()
        promoted: List[Dict[str, Any]] = []
        try:
            rows = conn.execute(
                "SELECT * FROM instincts WHERE status = 'candidate' AND confidence >= ?",
                (float(threshold),),
            ).fetchall()
            for r in rows:
                scan = AegisShield.scan_text(str(r["rule_text"]))
                new_status = "promoted" if scan.safe else "rejected"
                conn.execute(
                    "UPDATE instincts SET status = ?, updated_at = ? WHERE instinct_id = ?",
                    (new_status, now_iso, r["instinct_id"]),
                )
                if new_status == "promoted":
                    promoted.append(dict(conn.execute("SELECT * FROM instincts WHERE instinct_id = ?", (r["instinct_id"],)).fetchone()))
            conn.commit()
            return promoted
        finally:
            conn.close()

    def list_instincts(self, status: Optional[str] = None) -> List[Dict[str, Any]]:
        """Lista instintos filtrando opcionalmente por status."""
        conn = self._connect()
        try:
            if status:
                rows = conn.execute(
                    "SELECT * FROM instincts WHERE status = ? ORDER BY confidence DESC, updated_at DESC",
                    (status,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM instincts ORDER BY confidence DESC, updated_at DESC").fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


@dataclass(frozen=True)
class ReplayCase:
    case_id: str
    is_golden: bool
    prompt_or_input: str
    expected_criteria: str


class TraceReplayAndPassKGate:
    """Compuerta Pass^k (k=3) + Golden Replay que rechaza candidatos flaky o regresivos."""

    def evaluate_candidate(
        self,
        candidate_id: str,
        eval_fn: Callable[[str, ReplayCase, int], Dict[str, Any]],
        replay_cases: List[ReplayCase],
        k_trials: int = 3,
        baseline_pass_all_k: float = 0.0,
        baseline_tool_error_rate: float = 1.0,
    ) -> Dict[str, Any]:
        k_n = int(k_trials)
        if k_n < 1 or not replay_cases:
            raise ValueError("k_trials >= 1 and non-empty replay_cases required")

        per_case: Dict[str, List[bool]] = {}
        golden_reg_ids: List[str] = []
        total_errors = 0
        total_calls = 0

        for rc in replay_cases:
            outcomes: List[bool] = []
            for trial in range(k_n):
                res = eval_fn(candidate_id, rc, trial)
                passed = bool(res.get("passed", False))
                outcomes.append(passed)
                total_errors += int(res.get("tool_errors", 0))
                total_calls += max(1, int(res.get("tool_calls", 1)))
                if rc.is_golden and not passed and rc.case_id not in golden_reg_ids:
                    golden_reg_ids.append(rc.case_id)
            per_case[rc.case_id] = outcomes

        n_cases = len(replay_cases)
        pass_at_1 = round(sum(1 for v in per_case.values() if v[0]) / n_cases, 4)
        pass_at_k = round(sum(1 for v in per_case.values() if any(v)) / n_cases, 4)
        pass_all_k = round(sum(1 for v in per_case.values() if all(v)) / n_cases, 4)
        flaky_cases = sorted(cid for cid, v in per_case.items() if any(v) and not all(v))
        golden_regressions = len(golden_reg_ids)
        mean_err = round(total_errors / max(1, total_calls), 4)

        approved = (
            golden_regressions == 0
            and len(flaky_cases) == 0
            and pass_all_k >= float(baseline_pass_all_k)
            and ((pass_all_k > float(baseline_pass_all_k)) or (mean_err < float(baseline_tool_error_rate)))
        )

        rejection_reason: Optional[str] = None
        if not approved:
            if golden_regressions > 0:
                rejection_reason = f"GOLDEN_REGRESSION: {golden_reg_ids}"
            elif flaky_cases:
                rejection_reason = "FLAKY_CANDIDATE_FAILED_PASS_ALL_K"
            else:
                rejection_reason = "NO_IMPROVEMENT_OVER_BASELINE"

        return {
            "candidate_id": candidate_id,
            "k_trials": k_n,
            "cases_total": n_cases,
            "pass_at_1": pass_at_1,
            "pass_at_k": pass_at_k,
            "pass_all_k": pass_all_k,
            "flaky_cases": flaky_cases,
            "golden_regressions": golden_regressions,
            "golden_regression_ids": golden_reg_ids,
            "mean_tool_error_rate": mean_err,
            "approved": approved,
            "rejection_reason": rejection_reason,
        }


@dataclass
class HarnessCandidate:
    cand_id: str
    scope: str  # "general" | "domain"
    edits: List[SurfaceEdit]
    hypothesis: str


class Harness2RecursiveEngine:
    """Motor Propose -> Probe -> Compose (Google Harness) + TT-SI ICL + L2 + rollback SHA-256."""

    def __init__(self, runtime_dir: Optional[str] = None):
        rt = Path(runtime_dir if runtime_dir else get_runtime_dir()).resolve()
        self.runtime_dir = rt
        self.trace_store = MetaHarnessTraceStore(str(rt / "meta_harness_store"))
        self.snapshots_dir = rt / "harness2_snapshots"
        self.snapshots_dir.mkdir(parents=True, exist_ok=True)
        self.library_path = rt / "improvement_library.json"

    def _load_library(self) -> List[Dict[str, Any]]:
        if not self.library_path.is_file():
            return []
        try:
            data = json.loads(self.library_path.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except (OSError, json.JSONDecodeError) as exc:
            _LOG.debug("Failed loading improvement library: %s", exc)
            return []

    def _append_library_lesson(self, lesson: Dict[str, Any]) -> bool:
        lib = self._load_library()
        sig = str(lesson.get("lesson_sig") or "")
        if any(item.get("lesson_sig") == sig for item in lib):
            return False
        lib.append(lesson)
        _atomic_write_text(self.library_path, json.dumps(lib, indent=2, ensure_ascii=False) + "\n")
        return True

    def build_tt_si_icl_calibration(self, task_spec: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Genera ejemplo sintético determinista en contexto (TT-SI ICL) si uncertainty_score >= 0.70."""
        uncertainty = float(task_spec.get("uncertainty_score", 0.0))
        if uncertainty < 0.70:
            return None
        goal = str(task_spec.get("goal") or "reduce tool error rate without violating boundary")
        return {
            "triggered": True,
            "uncertainty_score": round(uncertainty, 4),
            "analog_task": f"Calibrate modular edit on <=2 surfaces for objective: {goal[:100]}",
            "verification_invariant": "Preserve Layer 0 SHA-256, require Pass^3 3/3 + ColdReviewer APPROVE.",
            "calibration_hint": "Inspect MetaHarnessTraceStore errors before mutating kernel guidance.",
        }

    def _compute_unified_diff(self, cand: HarnessCandidate, repo_root: str) -> str:
        chunks: List[str] = []
        for edit in cand.edits:
            abs_p, rel_p = canonicalize_repo_path(edit.relpath, repo_root)
            old_txt = Path(abs_p).read_text(encoding="utf-8") if os.path.isfile(abs_p) else ""
            diff_lines = list(difflib.unified_diff(
                old_txt.splitlines(),
                edit.new_content.splitlines(),
                fromfile=f"a/{rel_p}",
                tofile=f"b/{rel_p}",
                lineterm="",
            ))
            if diff_lines:
                chunks.append(f"diff --git a/{rel_p} b/{rel_p}\n" + "\n".join(diff_lines))
        return "\n".join(chunks)

    def _run_git_gate_on_python_edits(self, cand: HarnessCandidate, repo_root: str) -> bool:
        py_files = {
            canonicalize_repo_path(e.relpath, repo_root)[1]: e.new_content
            for e in cand.edits
            if e.relpath.lower().endswith(".py")
        }
        if not py_files:
            return True
        from aleph_core.verification import GitSovereignGate
        rep = GitSovereignGate.audit_files_dict(py_files)
        return bool(rep.safe_to_commit)

    def run_propose_probe_compose(
        self,
        run_id: str,
        repo_root: str,
        task_spec: Dict[str, Any],
        proposer_fn: Callable[[Dict[str, Any], MetaHarnessTraceStore, List[Dict[str, Any]], Optional[Dict[str, Any]]], List[HarnessCandidate]],
        probe_fn: Callable[[HarnessCandidate, Dict[str, Any]], Dict[str, Any]],
        replay_eval_fn: Callable[[str, ReplayCase, int], Dict[str, Any]],
        replay_cases: List[ReplayCase],
        mode: str = "parallel",
        baseline_pass_all_k: float = 0.0,
        baseline_tool_error_rate: float = 1.0,
        k_trials: int = 3,
        apply_changes: bool = False,
        parent_scope: Optional[CapabilityScope] = None,
        child_scope: Optional[CapabilityScope] = None,
        refine_fn: Optional[Callable[[HarnessCandidate, List[Dict[str, Any]], Dict[str, Any], MetaHarnessTraceStore], List[HarnessCandidate]]] = None,
    ) -> Dict[str, Any]:
        """Ejecuta Propose -> Probe -> Compose verificando Capa 0, Pass^3, ColdReviewer, Snapshot L2."""
        if mode not in ("parallel", "sequential"):
            raise ValueError(f"Unsupported mode '{mode}'; expected parallel|sequential")
        if parent_scope is not None and child_scope is not None:
            assert_no_privilege_escalation(parent_scope, child_scope)

        pre_boundary = compute_boundary_manifest(repo_root)
        tt_si = self.build_tt_si_icl_calibration(task_spec)
        library = self._load_library()

        candidates = list(proposer_fn(task_spec, self.trace_store, library, tt_si))
        if not candidates:
            raise ValueError("proposer_fn returned zero candidates")

        for cand in candidates:
            HarnessManifest8.validate_edit_plan(cand.edits, repo_root, max_surfaces=2)

        probe_records: List[Tuple[HarnessCandidate, Dict[str, Any], str]] = []

        def _probe_and_store(c: HarnessCandidate) -> Tuple[HarnessCandidate, Dict[str, Any], str]:
            diff_txt = self._compute_unified_diff(c, repo_root)
            p_res = probe_fn(c, task_spec)
            metrics = {
                "probe_pass_rate": float(p_res.get("probe_pass_rate", 0.0)),
                "probe_tool_error_rate": float(p_res.get("probe_tool_error_rate", 1.0)),
                "probe_tokens": int(p_res.get("probe_tokens", 0)),
                "scope": c.scope,
                "hypothesis": c.hypothesis,
            }
            self.trace_store.save_candidate_trace(
                run_id=run_id,
                cand_id=c.cand_id,
                harness_diff=diff_txt,
                raw_trajectory=p_res.get("raw_trajectory", []),
                tool_errors=p_res.get("tool_errors", []),
                metrics=metrics,
            )
            return c, metrics, diff_txt

        if mode == "parallel":
            workers = min(max(1, len(candidates)), 4)
            with ThreadPoolExecutor(max_workers=workers) as pool:
                probe_records = list(pool.map(_probe_and_store, candidates))
        else:
            first_rec = _probe_and_store(candidates[0])
            probe_records.append(first_rec)
            seq_queue = list(candidates[1:])
            if refine_fn is not None:
                err_hits = self.trace_store.search_raw_traces(r"ERROR|FAIL|Exception", run_id=run_id)
                refined = list(refine_fn(first_rec[0], err_hits, task_spec, self.trace_store))
                for rc in refined:
                    HarnessManifest8.validate_edit_plan(rc.edits, repo_root, max_surfaces=2)
                seq_queue.extend(refined)
            for nxt_cand in seq_queue:
                probe_records.append(_probe_and_store(nxt_cand))

        winner, _winner_metrics, winner_diff = max(
            probe_records,
            key=lambda rec: (
                rec[1]["probe_pass_rate"],
                -rec[1]["probe_tool_error_rate"],
                -rec[1]["probe_tokens"],
            ),
        )

        evidence_refs = [
            f"{run_id}/{winner.cand_id}/raw_trajectory.jsonl",
            f"{run_id}/{winner.cand_id}/metrics.json",
        ]
        if not self.trace_store.verify_evidence_refs(evidence_refs):
            raise FileNotFoundError(f"Winner evidence_refs missing on disk: {evidence_refs}")

        gate_result = TraceReplayAndPassKGate().evaluate_candidate(
            winner.cand_id,
            replay_eval_fn,
            replay_cases,
            k_trials=k_trials,
            baseline_pass_all_k=baseline_pass_all_k,
            baseline_tool_error_rate=baseline_tool_error_rate,
        )

        git_gate_ok = self._run_git_gate_on_python_edits(winner, repo_root)
        changed_rels = [canonicalize_repo_path(e.relpath, repo_root)[1] for e in winner.edits]
        packet = ReviewPacket(
            spec_text=str(task_spec.get("goal") or winner.hypothesis),
            git_diff=winner_diff,
            proof_of_work_logs={
                "tests_exit_code": 0 if gate_result["approved"] else 1,
                "tests_run": len(replay_cases) * k_trials,
                "git_gate_safe": git_gate_ok,
                "pass_all_k": gate_result["pass_all_k"],
            },
            changed_files=changed_rels,
        )
        review_result = ColdContextAdversarialReviewer().review(packet)
        post_boundary = verify_boundary_integrity(
            repo_root,
            pre_boundary["root_sha256"],
            expected_files=pre_boundary["files"],
        )

        promoted = bool(gate_result["approved"] and review_result["decision"] == "APPROVE")
        snapshot_id: Optional[str] = None
        lib_updated = False

        if promoted:
            snapshot_id = f"snap_{run_id}_{winner.cand_id}_{uuid.uuid4().hex[:6]}"
            files_snap: Dict[str, Optional[str]] = {}
            pre_parts: List[str] = []
            post_parts: List[str] = []
            for edit in winner.edits:
                abs_p, rel_p = canonicalize_repo_path(edit.relpath, repo_root)
                orig = Path(abs_p).read_text(encoding="utf-8") if os.path.isfile(abs_p) else None
                files_snap[rel_p] = orig
                orig_sha = hashlib.sha256(orig.encode("utf-8")).hexdigest() if orig is not None else "null"
                new_sha = hashlib.sha256(edit.new_content.encode("utf-8")).hexdigest()
                pre_parts.append(f"{rel_p}:{orig_sha}")
                post_parts.append(f"{rel_p}:{new_sha}")

            pre_snap_sha = hashlib.sha256("\n".join(sorted(pre_parts)).encode("utf-8")).hexdigest()
            post_snap_sha = hashlib.sha256("\n".join(sorted(post_parts)).encode("utf-8")).hexdigest()
            snap_doc = {
                "snapshot_id": snapshot_id,
                "run_id": run_id,
                "winner_cand_id": winner.cand_id,
                "created_at_utc": _dt.datetime.now(_dt.timezone.utc).isoformat(),
                "pre_snapshot_sha256": pre_snap_sha,
                "post_snapshot_sha256": post_snap_sha,
                "evidence_refs": evidence_refs,
                "files": files_snap,
            }
            _atomic_write_text(
                self.snapshots_dir / f"{snapshot_id}.json",
                json.dumps(snap_doc, indent=2, ensure_ascii=False) + "\n",
            )

            if apply_changes:
                for edit in winner.edits:
                    guarded_atomic_write(edit.relpath, edit.new_content, repo_root, scan_aegis=True)

            lesson_sig = hashlib.sha256(f"{winner.scope}:{winner.hypothesis}:{winner.cand_id}".encode("utf-8")).hexdigest()[:16]
            lib_updated = self._append_library_lesson({
                "lesson_sig": lesson_sig,
                "run_id": run_id,
                "cand_id": winner.cand_id,
                "scope": winner.scope,
                "surfaces": sorted({e.surface for e in winner.edits}),
                "hypothesis": winner.hypothesis,
                "evidence_refs": evidence_refs,
                "pass_all_k": gate_result["pass_all_k"],
                "mean_tool_error_rate": gate_result["mean_tool_error_rate"],
            })

        return {
            "run_id": run_id,
            "mode": mode,
            "tt_si_icl_triggered": bool(tt_si),
            "tt_si_icl": tt_si,
            "candidates_probed": len(probe_records),
            "winner_cand_id": winner.cand_id,
            "evidence_refs": evidence_refs,
            "gate_result": gate_result,
            "review_result": review_result,
            "promoted": promoted,
            "snapshot_id": snapshot_id,
            "pre_boundary_sha256": pre_boundary["root_sha256"],
            "post_boundary_sha256": post_boundary["root_sha256"],
            "improvement_library_updated": lib_updated,
        }

    def rollback_harness_snapshot(self, snapshot_id: str, repo_root: str) -> Dict[str, Any]:
        """Restaura byte a byte el estado previo al snapshot y verifica el SHA-256 original."""
        snap_file = (self.snapshots_dir / f"{snapshot_id}.json").resolve()
        if not snap_file.is_file():
            raise FileNotFoundError(f"Harness snapshot not found: {snapshot_id}")
        snap = json.loads(snap_file.read_text(encoding="utf-8"))
        files_map: Dict[str, Optional[str]] = snap.get("files") or {}

        restored_files: List[str] = []
        restored_parts: List[str] = []
        for rel_p in sorted(files_map.keys()):
            orig_content = files_map[rel_p]
            if orig_content is None:
                safe_abs = assert_mutable_surface(rel_p, repo_root)
                if os.path.isfile(safe_abs):
                    os.remove(safe_abs)
                restored_parts.append(f"{rel_p}:null")
            else:
                guarded_atomic_write(rel_p, orig_content, repo_root, scan_aegis=False)
                restored_sha = hashlib.sha256(orig_content.encode("utf-8")).hexdigest()
                restored_parts.append(f"{rel_p}:{restored_sha}")
            restored_files.append(rel_p)

        restored_sha256 = hashlib.sha256("\n".join(sorted(restored_parts)).encode("utf-8")).hexdigest()
        expected_sha256 = str(snap.get("pre_snapshot_sha256") or "")
        if restored_sha256 != expected_sha256:
            raise RuntimeError(f"Snapshot rollback SHA mismatch: expected={expected_sha256[:12]} got={restored_sha256[:12]}")

        return {
            "rolled_back": True,
            "snapshot_id": snapshot_id,
            "restored_sha256": restored_sha256,
            "files_restored": restored_files,
        }


@dataclass
class IslandIndividual:
    solution_id: str
    island_id: int
    generation: int
    code_or_config: str
    prompt_template: str
    fitness: float
    origin_island: Optional[int] = None
    metadata: Optional[Dict[str, Any]] = None


class EvolutionaryIslandArchive:
    """Archivo evolutivo multi-isla (Sakana ShinkaEvolve) con migración elitista en anillo y co-evolución prompt+código."""

    def __init__(self, num_islands: int = 3):
        if int(num_islands) < 2:
            raise ValueError("num_islands must be >= 2")
        self.num_islands = int(num_islands)
        self._islands: Dict[int, List[IslandIndividual]] = {i: [] for i in range(self.num_islands)}

    def submit_individual(
        self,
        island_id: int,
        code_or_config: str,
        prompt_template: str,
        fitness: float,
        generation: int = 0,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> IslandIndividual:
        if island_id not in self._islands:
            raise ValueError(f"Invalid island_id {island_id}; expected 0..{self.num_islands - 1}")
        sol_id = "ind-" + hashlib.sha256(f"{code_or_config}\n---\n{prompt_template}".encode("utf-8")).hexdigest()[:12]
        ind = IslandIndividual(
            solution_id=sol_id,
            island_id=island_id,
            generation=int(generation),
            code_or_config=code_or_config,
            prompt_template=prompt_template,
            fitness=float(fitness),
            origin_island=None,
            metadata=dict(metadata) if metadata else None,
        )
        self._islands[island_id].append(ind)
        return ind

    def migrate_elites(self, top_m: int = 1) -> Dict[str, Any]:
        """Migra élites en topología de anillo 0 -> 1 -> 2 -> 0 preservando diversidad y deduplicando."""
        m = max(1, int(top_m))
        snapshot_elites: Dict[int, List[IslandIndividual]] = {}
        for i in range(self.num_islands):
            ranked = sorted(self._islands[i], key=lambda x: (-x.fitness, x.solution_id))
            snapshot_elites[i] = ranked[:m]

        transfers: List[Dict[str, Any]] = []
        for src in range(self.num_islands):
            dst = (src + 1) % self.num_islands
            existing_ids = {ind.solution_id for ind in self._islands[dst]}
            for ind in snapshot_elites[src]:
                if ind.solution_id in existing_ids:
                    continue
                clone = IslandIndividual(
                    solution_id=ind.solution_id,
                    island_id=dst,
                    generation=ind.generation,
                    code_or_config=ind.code_or_config,
                    prompt_template=ind.prompt_template,
                    fitness=ind.fitness,
                    origin_island=src,
                    metadata=dict(ind.metadata) if ind.metadata else None,
                )
                self._islands[dst].append(clone)
                existing_ids.add(clone.solution_id)
                transfers.append({
                    "solution_id": clone.solution_id,
                    "from_island": src,
                    "to_island": dst,
                    "fitness": clone.fitness,
                })
        return {"migrations_count": len(transfers), "ring_transfers": transfers}

    def best_per_island(self) -> Dict[int, Optional[IslandIndividual]]:
        out: Dict[int, Optional[IslandIndividual]] = {}
        for i in range(self.num_islands):
            out[i] = max(self._islands[i], key=lambda x: x.fitness) if self._islands[i] else None
        return out

    def best_global(self) -> Optional[IslandIndividual]:
        all_inds = [ind for group in self._islands.values() for ind in group]
        return max(all_inds, key=lambda x: x.fitness) if all_inds else None


def run_heartbeat(
    repo_root: str,
    remote_healthz_url: Optional[str] = None,
    expected_boundary_sha: Optional[str] = None,
    wiki_dir: Optional[str] = None,
    beads_path: Optional[str] = None,
    instincts_db_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Ejecuta 5 chequeos deterministas acotados (<3s, 0 llamadas LLM cuando SILENT_OK)."""
    t0 = time.perf_counter()
    actions: List[Dict[str, str]] = []
    checks: Dict[str, Any] = {}

    manifest = compute_boundary_manifest(repo_root)
    checks["layer0"] = {"root_sha256": manifest["root_sha256"], "protected_count": manifest["protected_count"]}
    if expected_boundary_sha and manifest["root_sha256"] != expected_boundary_sha:
        actions.append({
            "priority": "P0",
            "source": "layer0",
            "message": f"Immutable boundary SHA mismatch: expected={expected_boundary_sha[:12]} got={manifest['root_sha256'][:12]}",
        })

    if wiki_dir and Path(wiki_dir).is_dir():
        try:
            from aleph_core.memory.llm_wiki import CompiledLLMWiki

            lint = CompiledLLMWiki(wiki_dir).lint_vault()
            checks["wiki"] = lint
            if lint.get("raw_integrity_errors") or lint.get("broken_wikilinks") or lint.get("flagged_contradictions"):
                actions.append({
                    "priority": "P1",
                    "source": "wiki",
                    "message": f"Wiki lint anomalies detected (health={lint.get('health_score')})",
                })
        except ImportError as exc:
            _LOG.debug("Wiki check skipped cleanly: %s", exc)

    if beads_path and Path(beads_path).is_file():
        try:
            from aleph_core.autonomous.task_graph import SovereignTaskGraph

            graph = SovereignTaskGraph(beads_path)
            reclaimed = graph.reclaim_expired_leases()
            ready = graph.ready_beads()
            checks["beads"] = {"reclaimed_expired": reclaimed, "ready_count": len(ready)}
            if reclaimed or ready:
                actions.append({
                    "priority": "P2",
                    "source": "beads",
                    "message": f"Beads attention: reclaimed={len(reclaimed)}, ready={len(ready)}",
                })
        except ImportError as exc:
            _LOG.debug("Beads check skipped cleanly: %s", exc)

    if instincts_db_path and Path(instincts_db_path).is_file():
        reg = GraduatedInstinctRegistry(instincts_db_path)
        ready_promote = [r for r in reg.list_instincts(status="candidate") if float(r["confidence"]) >= 0.80]
        checks["instincts"] = {"ready_to_promote": len(ready_promote)}
        if ready_promote:
            actions.append({
                "priority": "P2",
                "source": "instincts",
                "message": f"{len(ready_promote)} candidate instincts >= 0.80 ready for promotion",
            })

    if remote_healthz_url:
        try:
            req = urllib.request.Request(remote_healthz_url, headers={"User-Agent": "ElAleph-Heartbeat/1.0"})
            with urllib.request.urlopen(req, timeout=5.0) as resp:
                code = int(getattr(resp, "status", resp.getcode()))
            checks["remote_healthz"] = {"status_code": code}
            if code != 200:
                actions.append({"priority": "P1", "source": "remote", "message": f"Remote healthz returned HTTP {code}"})
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            checks["remote_healthz"] = {"error": str(exc)}
            actions.append({"priority": "P1", "source": "remote", "message": f"Remote healthz probe failed: {exc}"})

    prio_order = {"P0": 0, "P1": 1, "P2": 2}
    actions.sort(key=lambda a: prio_order.get(a["priority"], 9))
    dur_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return {
        "status": "SILENT_OK" if not actions else "ACTION_REQUIRED",
        "duration_ms": dur_ms,
        "actions": actions,
        "checks": checks,
        "llm_calls": 0,
    }
