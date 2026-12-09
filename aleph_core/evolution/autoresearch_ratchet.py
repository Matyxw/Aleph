"""Motor Ratchet autónomo universal sobre git worktree real con sello SHA-256 anti-tamper y escape MAP-Elites."""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from aleph_core.config import get_runtime_dir

_LOG = logging.getLogger(__name__)

_SECRET_ENV_RE = re.compile(
    r"(?:API_KEY|SECRET|TOKEN|PASSWORD|CREDENTIAL|AUTH0|GEMINI_API|OPENAI|ANTHROPIC|SUPABASE_SERVICE)",
    re.IGNORECASE,
)


class EvaluatorTamperedError(RuntimeError):
    """Error crítico lanzado cuando el evaluador inmutable es modificado antes o durante una corrida."""


class RatchetScopeViolationError(ValueError):
    """Error lanzado cuando un proposal intenta salir de repo_root o mutar otro archivo distinto de target_file."""


class RatchetBudgetError(RuntimeError):
    """Error de presupuesto o configuración inválida en AutoResearchRatchet."""


@dataclass
class RatchetSpec:
    repo_root: str
    target_file: str
    evaluator_path: str
    evaluator_cmd: List[str]
    program_md: str
    direction: str = "minimize"
    min_delta: float = 1e-9
    time_budget_sec: float = 30.0
    max_iterations: int = 8
    stagnation_escape_k: int = 3
    results_tsv_path: Optional[str] = None
    cleanup_worktree: bool = True


@dataclass
class Proposal:
    hypothesis: str
    strategy_family: str
    new_content: str
    target_file_override: Optional[str] = None


@dataclass
class RatchetContext:
    iteration: int
    current_code: str
    best_metric: float
    baseline_metric: float
    mode: str
    consecutive_discards: int
    recent_history: List[Dict[str, Any]]
    tabu_signatures: Set[str]
    forbidden_recent_families: List[str]
    elite_archive: Dict[str, Dict[str, Any]]
    program_md: str


@dataclass
class RatchetReport:
    run_id: str
    baseline_metric: float
    best_metric: float
    improvement_pct: float
    kept_count: int
    discarded_count: int
    duplicate_skipped_count: int
    crash_count: int
    escape_jumps_triggered: int
    best_commit_sha: str
    best_code: str
    results_tsv_path: str
    map_elites_niches: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    evaluator_sha256_verified: bool = True
    worktrees_remaining: int = 0


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _code_signature(text: str) -> str:
    normalized = re.sub(r"\s+", " ", text).strip().encode("utf-8")
    return hashlib.sha256(normalized).hexdigest()


def _sanitized_subprocess_env() -> Dict[str, str]:
    clean: Dict[str, str] = {}
    for k, v in os.environ.items():
        if _SECRET_ENV_RE.search(k):
            continue
        clean[k] = v
    clean["PYTHONDONTWRITEBYTECODE"] = "1"
    return clean


def _git_run(args: List[str], cwd: Path, check: bool = True, timeout: float = 30.0) -> subprocess.CompletedProcess:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if check and proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed ({proc.returncode}): {proc.stderr.strip() or proc.stdout.strip()}")
    return proc


def _resolve_within_repo(repo_abs: Path, rel_path: str) -> Path:
    candidate = (repo_abs / rel_path).resolve()
    if repo_abs not in candidate.parents:
        raise RatchetScopeViolationError(f"Path escapes repo_root: {rel_path}")
    return candidate


def _kill_process_tree(proc: subprocess.Popen) -> None:
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
                text=True,
                timeout=10,
            )
        except (subprocess.SubprocessError, OSError) as exc:
            _LOG.debug("taskkill error for pid %s: %s", proc.pid, exc)
    try:
        proc.kill()
    except OSError as exc:
        _LOG.debug("proc.kill skipped for pid %s: %s", proc.pid, exc)
    try:
        proc.communicate(timeout=5)
    except (subprocess.SubprocessError, OSError) as exc:
        _LOG.debug("proc.communicate wait after kill failed: %s", exc)


def _is_strict_improvement(new_m: float, best_m: float, direction: str, min_delta: float) -> bool:
    delta = abs(float(min_delta))
    if direction == "minimize":
        return (best_m - new_m) >= delta and new_m < best_m
    return (new_m - best_m) >= delta and new_m > best_m


def _load_program_text(program_md: str, repo_abs: Path) -> str:
    raw = str(program_md or "").strip()
    if raw and "\n" not in raw and len(raw) < 260:
        p = Path(raw) if Path(raw).is_absolute() else (repo_abs / raw)
        if p.is_file():
            return p.read_text(encoding="utf-8")
    return raw


class AutoResearchRatchet:
    """Ejecuta búsqueda autónoma tipo ratchet en git worktree aislado con hash SHA-256 anti-tamper y MAP-Elites."""

    def __init__(self, spec: RatchetSpec):
        self.spec = spec
        if self.spec.direction not in ("minimize", "maximize"):
            raise RatchetBudgetError(f"Invalid direction '{self.spec.direction}'; expected minimize|maximize")
        if self.spec.max_iterations < 0 or self.spec.time_budget_sec <= 0:
            raise RatchetBudgetError("Invalid max_iterations or time_budget_sec")

    def _run_evaluator(self, wt_dir: Path, cmd: List[str], timeout_sec: float) -> Tuple[int, Optional[float], bool, bool, str]:
        proc = subprocess.Popen(
            cmd,
            cwd=str(wt_dir),
            env=_sanitized_subprocess_env(),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        timed_out = False
        try:
            stdout, stderr = proc.communicate(timeout=timeout_sec)
            rc = int(proc.returncode or 0)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill_process_tree(proc)
            return -1, None, False, True, "TIMEOUT_EXPIRED"

        if rc != 0:
            return rc, None, False, False, (stderr or stdout or "").strip()

        lines = [ln.strip() for ln in (stdout or "").splitlines() if ln.strip()]
        if not lines:
            return rc, None, False, False, "EMPTY_EVALUATOR_STDOUT"
        try:
            payload = json.loads(lines[-1])
        except json.JSONDecodeError as exc:
            return rc, None, False, False, f"INVALID_JSON_STDOUT: {exc}"
        if not isinstance(payload, dict) or "metric" not in payload:
            return rc, None, False, False, "MISSING_METRIC_FIELD"
        return rc, float(payload["metric"]), bool(payload.get("passed", False)), False, ""

    def _append_tsv_row(self, fh: Any, row: List[Any]) -> None:
        clean_cells = [str(c).replace("\t", " ").replace("\n", " ").replace("\r", "") for c in row]
        fh.write("\t".join(clean_cells) + "\n")
        fh.flush()

    def _reset_worktree(self, wt_dir: Path, sha: str) -> None:
        _git_run(["reset", "--hard", sha], cwd=wt_dir)
        _git_run(["clean", "-fd"], cwd=wt_dir)

    def run(self, proposer: Callable[[RatchetContext], Optional[Proposal]]) -> RatchetReport:
        """Ejecuta baseline + iteraciones exploratorias/explotación manteniendo invariantes Git y SHA-256."""
        repo_abs = Path(self.spec.repo_root).resolve()
        inside = _git_run(["rev-parse", "--is-inside-work-tree"], cwd=repo_abs)
        if inside.stdout.strip().lower() != "true":
            raise RatchetBudgetError(f"Not a valid Git repository: {repo_abs}")

        target_abs = _resolve_within_repo(repo_abs, self.spec.target_file)
        if not target_abs.is_file():
            raise RatchetScopeViolationError(f"target_file does not exist inside repo: {self.spec.target_file}")
        target_rel = target_abs.relative_to(repo_abs).as_posix()

        eval_raw = Path(self.spec.evaluator_path)
        eval_abs = eval_raw.resolve() if eval_raw.is_absolute() else (repo_abs / eval_raw).resolve()
        if not eval_abs.is_file():
            raise FileNotFoundError(f"Evaluator not found: {eval_abs}")
        if eval_abs == target_abs:
            raise RatchetScopeViolationError("target_file cannot be the same file as evaluator_path")
        eval_rel: Optional[str] = None
        if repo_abs in eval_abs.parents:
            eval_rel = eval_abs.relative_to(repo_abs).as_posix()

        expected_eval_sha = _sha256_file(eval_abs)
        program_text = _load_program_text(self.spec.program_md, repo_abs)
        run_id = uuid.uuid4().hex[:10]
        branch_name = f"aleph/ratchet-{run_id}"
        wt_parent = Path(tempfile.mkdtemp(prefix=f"aleph_ratchet_{run_id}_")).resolve()
        wt_dir = wt_parent / "wt"

        tsv_path = Path(self.spec.results_tsv_path).resolve() if self.spec.results_tsv_path else (
            Path(get_runtime_dir(str(repo_abs))) / f"ratchet_{run_id}_results.tsv"
        )
        tsv_path.parent.mkdir(parents=True, exist_ok=True)

        from aleph_core.security.aegis_shield import AegisShield

        _git_run(["worktree", "add", "-b", branch_name, str(wt_dir), "HEAD"], cwd=repo_abs)

        try:
            target_in_wt = wt_dir / target_rel
            eval_in_wt = (wt_dir / eval_rel) if eval_rel is not None else eval_abs
            if not eval_in_wt.is_file():
                raise FileNotFoundError(f"Evaluator missing inside worktree: {eval_in_wt}")

            with open(tsv_path, "w", encoding="utf-8") as tsv_fh:
                self._append_tsv_row(
                    tsv_fh,
                    ["iter", "commit", "mode", "strategy_family", "metric", "delta", "status", "duration_sec", "hypothesis"],
                )

                t_base = time.perf_counter()
                rc0, m0, ok0, to0, err0 = self._run_evaluator(wt_dir, self.spec.evaluator_cmd, self.spec.time_budget_sec)
                dur0 = round(time.perf_counter() - t_base, 4)
                if _sha256_file(eval_in_wt) != expected_eval_sha:
                    self._reset_worktree(wt_dir, _git_run(["rev-parse", "HEAD"], cwd=wt_dir).stdout.strip())
                    raise EvaluatorTamperedError("Evaluator modified during baseline execution")
                if to0 or rc0 != 0 or m0 is None or not ok0:
                    raise RatchetBudgetError(f"Baseline evaluator failed (rc={rc0}, passed={ok0}, err={err0})")

                baseline_metric = float(m0)
                best_metric = baseline_metric
                last_good_sha = _git_run(["rev-parse", "HEAD"], cwd=wt_dir).stdout.strip()
                best_code = target_in_wt.read_text(encoding="utf-8")
                self._append_tsv_row(
                    tsv_fh,
                    [0, last_good_sha[:8], "BASELINE", "baseline", f"{baseline_metric:.6g}", "0", "BASELINE", dur0, "initial baseline"],
                )

                kept_count = 0
                discarded_count = 0
                dup_count = 0
                crash_count = 0
                escape_jumps = 0
                consecutive_discards = 0
                tabu: Set[str] = {_code_signature(best_code)}
                recent_history: List[Dict[str, Any]] = []
                recent_families: List[str] = []
                elite_archive: Dict[str, Dict[str, Any]] = {}

                for it in range(1, self.spec.max_iterations + 1):
                    if _sha256_file(eval_in_wt) != expected_eval_sha:
                        raise EvaluatorTamperedError("Evaluator SHA-256 mismatch before iteration")

                    if consecutive_discards >= self.spec.stagnation_escape_k:
                        mode = "EXPLORATORY_JUMP"
                        escape_jumps += 1
                        forbidden = list(dict.fromkeys(recent_families[-self.spec.stagnation_escape_k :]))
                    else:
                        mode = "EXPLOIT"
                        forbidden = []

                    ctx = RatchetContext(
                        iteration=it,
                        current_code=best_code,
                        best_metric=best_metric,
                        baseline_metric=baseline_metric,
                        mode=mode,
                        consecutive_discards=consecutive_discards,
                        recent_history=list(recent_history[-8:]),
                        tabu_signatures=set(tabu),
                        forbidden_recent_families=forbidden,
                        elite_archive={k: dict(v) for k, v in elite_archive.items()},
                        program_md=program_text,
                    )
                    proposal = proposer(ctx)
                    if proposal is None:
                        break

                    if proposal.target_file_override is not None:
                        override_abs = _resolve_within_repo(wt_dir, proposal.target_file_override)
                        if override_abs.relative_to(wt_dir).as_posix() != target_rel:
                            raise RatchetScopeViolationError(
                                f"Scope violation: attempted edit on {proposal.target_file_override} != {target_rel}"
                            )

                    scan = AegisShield.scan_text(proposal.new_content)
                    if not scan.safe:
                        self._reset_worktree(wt_dir, last_good_sha)
                        discarded_count += 1
                        consecutive_discards += 1
                        recent_families.append(proposal.strategy_family)
                        self._append_tsv_row(
                            tsv_fh,
                            [it, last_good_sha[:8], mode, proposal.strategy_family, "", "0", "AEGIS_BLOCKED", 0.0, proposal.hypothesis],
                        )
                        continue

                    sig = _code_signature(proposal.new_content)
                    if sig in tabu:
                        dup_count += 1
                        consecutive_discards += 1
                        recent_families.append(proposal.strategy_family)
                        recent_history.append({
                            "iteration": it, "mode": mode, "strategy_family": proposal.strategy_family,
                            "status": "DUPLICATE_SKIPPED", "metric": None,
                        })
                        self._append_tsv_row(
                            tsv_fh,
                            [it, last_good_sha[:8], mode, proposal.strategy_family, "", "0", "DUPLICATE_SKIPPED", 0.0, proposal.hypothesis],
                        )
                        continue

                    target_in_wt.write_text(proposal.new_content, encoding="utf-8")
                    t_it = time.perf_counter()
                    rc, metric, passed, timed_out, err_msg = self._run_evaluator(
                        wt_dir, self.spec.evaluator_cmd, self.spec.time_budget_sec
                    )
                    dur_it = round(time.perf_counter() - t_it, 4)

                    if _sha256_file(eval_in_wt) != expected_eval_sha:
                        self._reset_worktree(wt_dir, last_good_sha)
                        raise EvaluatorTamperedError("Evaluator modified during candidate execution")

                    st_proc = _git_run(["status", "--porcelain"], cwd=wt_dir)
                    unauthorized_dirty = False
                    for sline in st_proc.stdout.splitlines():
                        if len(sline) < 4:
                            continue
                        changed_rel = sline[3:].strip().strip('"').replace("\\", "/")
                        parts = [pt for pt in changed_rel.split("/") if pt]
                        if changed_rel == target_rel or "__pycache__" in parts or changed_rel.endswith(".pyc"):
                            continue
                        unauthorized_dirty = True
                        break

                    if unauthorized_dirty:
                        self._reset_worktree(wt_dir, last_good_sha)
                        raise EvaluatorTamperedError("Candidate modified unauthorized files outside target_file")

                    recent_families.append(proposal.strategy_family)
                    tabu.add(sig)

                    if timed_out:
                        self._reset_worktree(wt_dir, last_good_sha)
                        crash_count += 1
                        consecutive_discards += 1
                        self._append_tsv_row(
                            tsv_fh,
                            [it, last_good_sha[:8], mode, proposal.strategy_family, "", "0", "TIMEOUT_CRASH", dur_it, proposal.hypothesis],
                        )
                        recent_history.append({
                            "iteration": it, "mode": mode, "strategy_family": proposal.strategy_family,
                            "status": "TIMEOUT_CRASH", "metric": None,
                        })
                        continue

                    if rc != 0 or metric is None or not passed:
                        self._reset_worktree(wt_dir, last_good_sha)
                        crash_count += 1
                        consecutive_discards += 1
                        self._append_tsv_row(
                            tsv_fh,
                            [it, last_good_sha[:8], mode, proposal.strategy_family, "", "0", "CRASH", dur_it, f"{proposal.hypothesis} ({err_msg[:40]})"],
                        )
                        recent_history.append({
                            "iteration": it, "mode": mode, "strategy_family": proposal.strategy_family,
                            "status": "CRASH", "metric": None,
                        })
                        continue

                    delta_val = round(metric - best_metric, 6)
                    if _is_strict_improvement(metric, best_metric, self.spec.direction, self.spec.min_delta):
                        _git_run(["add", target_rel], cwd=wt_dir)
                        commit_msg = f"ratchet(iter-{it}): {proposal.hypothesis[:60]} [metric={metric:.6g}]"
                        _git_run(
                            ["-c", "user.name=AlephRatchet", "-c", "user.email=ratchet@aleph.local", "commit", "-m", commit_msg],
                            cwd=wt_dir,
                        )
                        last_good_sha = _git_run(["rev-parse", "HEAD"], cwd=wt_dir).stdout.strip()
                        best_metric = metric
                        best_code = proposal.new_content
                        consecutive_discards = 0
                        kept_count += 1
                        status_str = "KEEP_ESCAPE" if mode == "EXPLORATORY_JUMP" else "KEEP"

                        prev_niche = elite_archive.get(proposal.strategy_family)
                        if prev_niche is None or _is_strict_improvement(
                            metric, float(prev_niche["best_metric"]), self.spec.direction, 0.0
                        ):
                            elite_archive[proposal.strategy_family] = {
                                "iteration": it,
                                "commit": last_good_sha,
                                "best_metric": metric,
                                "hypothesis": proposal.hypothesis,
                                "code": proposal.new_content,
                            }
                    else:
                        self._reset_worktree(wt_dir, last_good_sha)
                        discarded_count += 1
                        consecutive_discards += 1
                        status_str = "DISCARD"

                    self._append_tsv_row(
                        tsv_fh,
                        [it, last_good_sha[:8], mode, proposal.strategy_family, f"{metric:.6g}", f"{delta_val:.6g}", status_str, dur_it, proposal.hypothesis],
                    )
                    recent_history.append({
                        "iteration": it, "mode": mode, "strategy_family": proposal.strategy_family,
                        "status": status_str, "metric": metric,
                    })

            if abs(baseline_metric) > 1e-12:
                if self.spec.direction == "minimize":
                    imp_pct = round(((baseline_metric - best_metric) / abs(baseline_metric)) * 100.0, 2)
                else:
                    imp_pct = round(((best_metric - baseline_metric) / abs(baseline_metric)) * 100.0, 2)
            else:
                imp_pct = 0.0

            return RatchetReport(
                run_id=run_id,
                baseline_metric=baseline_metric,
                best_metric=best_metric,
                improvement_pct=imp_pct,
                kept_count=kept_count,
                discarded_count=discarded_count,
                duplicate_skipped_count=dup_count,
                crash_count=crash_count,
                escape_jumps_triggered=escape_jumps,
                best_commit_sha=last_good_sha,
                best_code=best_code,
                results_tsv_path=str(tsv_path),
                map_elites_niches=elite_archive,
                evaluator_sha256_verified=True,
                worktrees_remaining=0,
            )
        finally:
            if self.spec.cleanup_worktree:
                _git_run(["worktree", "remove", "--force", str(wt_dir)], cwd=repo_abs, check=False)
                _git_run(["worktree", "prune"], cwd=repo_abs, check=False)
                _git_run(["branch", "-D", branch_name], cwd=repo_abs, check=False)
                shutil.rmtree(wt_parent, ignore_errors=True)
