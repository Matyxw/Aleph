"""Grafo persistente de tareas DAG estilo Beads (.aleph/beads.jsonl) con leases TTL, Proof-of-Work y handoffs <= 250 BPE."""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import threading
import time
from typing import Any, Dict, List, Optional, Set, Tuple

from aleph_core.router.dispatcher import estimate_bpe_tokens

_LOG = logging.getLogger(__name__)

VALID_STATUSES = frozenset({"open", "in_progress", "closed", "compacted"})
VALID_KINDS = frozenset({"task", "bug", "feature", "epic", "spike"})
_RESOLVED_DEP_STATUSES = frozenset({"closed", "compacted"})
_HEX_EVIDENCE_RE = re.compile(r"^[0-9a-fA-F]{16,64}$")


class CyclicDependencyError(ValueError):
    """Error lanzado al intentar introducir una auto-dependencia o ciclo en el DAG."""


class BeadNotFoundError(KeyError):
    """Error lanzado cuando un bead_id o dependencia referenciada no existe en el grafo."""


class BeadAlreadyClaimedError(RuntimeError):
    """Error lanzado cuando otro worker posee un lease activo sobre el bead."""


class BeadBlockedError(RuntimeError):
    """Error lanzado al reclamar un bead con dependencias aún no cerradas."""


class InvalidBeadTransitionError(ValueError):
    """Error lanzado ante una transición de estado ilegal en el ciclo de vida del bead."""


def _utc_now(now_utc: Optional[_dt.datetime] = None) -> _dt.datetime:
    if now_utc is None:
        return _dt.datetime.now(_dt.timezone.utc)
    if now_utc.tzinfo is None:
        return now_utc.replace(tzinfo=_dt.timezone.utc)
    return now_utc.astimezone(_dt.timezone.utc)


def _parse_iso(ts: Optional[str]) -> Optional[_dt.datetime]:
    if not ts:
        return None
    try:
        dt = _dt.datetime.fromisoformat(str(ts))
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=_dt.timezone.utc)
    except ValueError:
        return None


def _atomic_write_lines(path: Path, lines: List[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = ("\n".join(lines) + ("\n" if lines else "")).encode("utf-8")
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with open(tmp, "wb") as fh:
        fh.write(payload)
        fh.flush()
        os.fsync(fh.fileno())
    for attempt in range(5):
        try:
            os.replace(tmp, path)
            return
        except PermissionError as exc:
            if attempt == 4:
                raise
            _LOG.debug("Transient os.replace lock on %s, retrying: %s", path, exc)
            time.sleep(0.02 * (attempt + 1))


def _atomic_append_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = path.read_text(encoding="utf-8") if path.is_file() else ""
    new_data = existing.rstrip("\n") + ("\n" if existing else "") + text.rstrip("\n") + "\n"
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with open(tmp, "wb") as fh:
        fh.write(new_data.encode("utf-8"))
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


class SovereignTaskGraph:
    """Grafo DAG persistente en JSONL amigable con Git para coordinación determinista 1-tarea = 1-sesión."""

    def __init__(self, jsonl_path: str):
        self.jsonl_path = Path(jsonl_path).resolve()
        self._lock = threading.RLock()

    def _load(self) -> Dict[str, Dict[str, Any]]:
        if not self.jsonl_path.is_file():
            return {}
        records: Dict[str, Dict[str, Any]] = {}
        for line in self.jsonl_path.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if not s:
                continue
            obj = json.loads(s)
            bid = str(obj["id"])
            records[bid] = obj
        return records

    def _save(self, records: Dict[str, Dict[str, Any]]) -> None:
        ordered = sorted(records.values(), key=lambda b: (str(b.get("created_at", "")), str(b.get("id", ""))))
        lines = [json.dumps(item, separators=(",", ":"), ensure_ascii=False) for item in ordered]
        _atomic_write_lines(self.jsonl_path, lines)

    def _assert_acyclic(self, records: Dict[str, Dict[str, Any]]) -> None:
        white, gray, black = 0, 1, 2
        color: Dict[str, int] = {bid: white for bid in records}

        def dfs(node: str) -> None:
            color[node] = gray
            for dep in records[node].get("depends_on") or []:
                if dep not in records:
                    continue
                if color[dep] == gray:
                    raise CyclicDependencyError(f"Cycle detected in task DAG involving {node} -> {dep}")
                if color[dep] == white:
                    dfs(dep)
            color[node] = black

        for bid in sorted(records.keys()):
            if color[bid] == white:
                dfs(bid)

    def list_beads(self) -> List[Dict[str, Any]]:
        """Retorna todos los beads ordenados determinísticamente."""
        with self._lock:
            recs = self._load()
            return sorted(recs.values(), key=lambda b: (str(b.get("created_at", "")), str(b.get("id", ""))))

    def get_bead(self, bead_id: str) -> Dict[str, Any]:
        with self._lock:
            recs = self._load()
            if bead_id not in recs:
                raise BeadNotFoundError(f"Bead not found: {bead_id}")
            return dict(recs[bead_id])

    def create_bead(
        self,
        title: str,
        kind: str = "task",
        depends_on: Optional[List[str]] = None,
        spec_ref: Optional[str] = None,
        priority: int = 2,
    ) -> Dict[str, Any]:
        """Crea un bead validando dependencias existentes y aciclicidad DFS."""
        clean_title = str(title or "").strip()
        if not clean_title:
            raise ValueError("Bead title cannot be empty")
        if kind not in VALID_KINDS:
            raise ValueError(f"Invalid bead kind '{kind}'; expected one of {sorted(VALID_KINDS)}")
        prio = int(priority)
        if not (0 <= prio <= 4):
            raise ValueError("priority must be in range 0..4")

        with self._lock:
            recs = self._load()
            deps = [str(d).strip() for d in (depends_on or []) if str(d).strip()]
            deps = list(dict.fromkeys(deps))
            for d in deps:
                if d not in recs:
                    raise BeadNotFoundError(f"Dependency bead not found: {d}")

            now_iso = _utc_now().isoformat()
            salt = 0
            while True:
                digest = hashlib.sha256(f"{clean_title}:{kind}:{now_iso}:{salt}".encode("utf-8")).hexdigest()[:6]
                cand_id = f"bd-{digest}"
                if cand_id not in recs:
                    break
                salt += 1

            bead: Dict[str, Any] = {
                "id": cand_id,
                "title": clean_title,
                "kind": kind,
                "status": "open",
                "priority": prio,
                "depends_on": deps,
                "spec_ref": str(spec_ref).strip() if spec_ref else None,
                "owner_worker": None,
                "lease_expires_at": None,
                "evidence_sha256": None,
                "close_summary": None,
                "created_at": now_iso,
                "updated_at": now_iso,
            }
            recs[cand_id] = bead
            self._assert_acyclic(recs)
            self._save(recs)
            return dict(bead)

    def add_dependency(self, bead_id: str, depends_on_id: str) -> Dict[str, Any]:
        """Agrega arco `bead_id -> depends_on_id` validando inexistencia de ciclos antes de persistir."""
        if bead_id == depends_on_id:
            raise CyclicDependencyError("Self-dependency forbidden")
        with self._lock:
            recs = self._load()
            if bead_id not in recs:
                raise BeadNotFoundError(f"Bead not found: {bead_id}")
            if depends_on_id not in recs:
                raise BeadNotFoundError(f"Dependency bead not found: {depends_on_id}")

            candidate = {k: dict(v, depends_on=list(v.get("depends_on") or [])) for k, v in recs.items()}
            if depends_on_id not in candidate[bead_id]["depends_on"]:
                candidate[bead_id]["depends_on"].append(depends_on_id)
            self._assert_acyclic(candidate)
            candidate[bead_id]["updated_at"] = _utc_now().isoformat()
            self._save(candidate)
            return dict(candidate[bead_id])

    def _reclaim_expired_unlocked(self, recs: Dict[str, Dict[str, Any]], now_dt: _dt.datetime) -> List[str]:
        reclaimed: List[str] = []
        now_iso = now_dt.isoformat()
        for bid, bead in recs.items():
            if bead.get("status") == "in_progress":
                exp_dt = _parse_iso(bead.get("lease_expires_at"))
                if exp_dt is not None and exp_dt <= now_dt:
                    bead["status"] = "open"
                    bead["owner_worker"] = None
                    bead["lease_expires_at"] = None
                    bead["updated_at"] = now_iso
                    reclaimed.append(bid)
        if reclaimed:
            self._save(recs)
        return sorted(reclaimed)

    def reclaim_expired_leases(self, now_utc: Optional[_dt.datetime] = None) -> List[str]:
        """Recupera beads `in_progress` con lease expirado devolviéndolos a `open`."""
        with self._lock:
            recs = self._load()
            return self._reclaim_expired_unlocked(recs, _utc_now(now_utc))

    def _ready_from_recs(self, recs: Dict[str, Dict[str, Any]]) -> List[Dict[str, Any]]:
        ready: List[Dict[str, Any]] = []
        for bead in recs.values():
            if bead.get("status") != "open":
                continue
            deps = bead.get("depends_on") or []
            if all(recs.get(d, {}).get("status") in _RESOLVED_DEP_STATUSES for d in deps):
                ready.append(dict(bead))
        ready.sort(key=lambda b: (int(b.get("priority", 2)), str(b.get("created_at", "")), str(b.get("id", ""))))
        return ready

    def ready_beads(self, now_utc: Optional[_dt.datetime] = None) -> List[Dict[str, Any]]:
        """Retorna beads `open` sin bloqueos pendientes, tras reclamar leases expirados."""
        with self._lock:
            recs = self._load()
            self._reclaim_expired_unlocked(recs, _utc_now(now_utc))
            return self._ready_from_recs(recs)

    def claim_bead(
        self,
        bead_id: str,
        worker_id: str,
        lease_sec: int = 600,
        now_utc: Optional[_dt.datetime] = None,
    ) -> Dict[str, Any]:
        """Adquiere bloqueo optimista con lease TTL o renueva idempotentemente para el mismo worker."""
        clean_worker = str(worker_id or "").strip()
        if not clean_worker:
            raise ValueError("worker_id cannot be empty")
        now_dt = _utc_now(now_utc)
        with self._lock:
            recs = self._load()
            self._reclaim_expired_unlocked(recs, now_dt)
            if bead_id not in recs:
                raise BeadNotFoundError(f"Bead not found: {bead_id}")
            bead = recs[bead_id]
            status = bead.get("status")
            if status in _RESOLVED_DEP_STATUSES:
                raise InvalidBeadTransitionError(f"Cannot claim {status} bead: {bead_id}")
            unmet = [d for d in (bead.get("depends_on") or []) if recs.get(d, {}).get("status") not in _RESOLVED_DEP_STATUSES]
            if unmet:
                raise BeadBlockedError(f"Bead {bead_id} blocked by open dependencies: {unmet}")

            exp_dt = _parse_iso(bead.get("lease_expires_at"))
            if status == "in_progress" and bead.get("owner_worker") != clean_worker:
                if exp_dt is None or exp_dt > now_dt:
                    raise BeadAlreadyClaimedError(f"Bead {bead_id} claimed by worker {bead.get('owner_worker')}")

            bead["status"] = "in_progress"
            bead["owner_worker"] = clean_worker
            bead["lease_expires_at"] = (now_dt + _dt.timedelta(seconds=max(1, int(lease_sec)))).isoformat()
            bead["updated_at"] = now_dt.isoformat()
            self._save(recs)
            return dict(bead)

    def release_bead(self, bead_id: str, worker_id: str, reason: str = "") -> Dict[str, Any]:
        """Libera voluntariamente un bead `in_progress` de vuelta a `open`."""
        _ = reason
        clean_worker = str(worker_id or "").strip()
        with self._lock:
            recs = self._load()
            if bead_id not in recs:
                raise BeadNotFoundError(f"Bead not found: {bead_id}")
            bead = recs[bead_id]
            if bead.get("status") != "in_progress":
                raise InvalidBeadTransitionError(f"Cannot release bead in status {bead.get('status')}")
            if bead.get("owner_worker") != clean_worker:
                raise BeadAlreadyClaimedError(f"Worker {clean_worker} does not own bead {bead_id}")
            bead["status"] = "open"
            bead["owner_worker"] = None
            bead["lease_expires_at"] = None
            bead["updated_at"] = _utc_now().isoformat()
            self._save(recs)
            return dict(bead)

    def close_bead(
        self,
        bead_id: str,
        evidence_sha256: str,
        summary: str,
        test_exit_code: int = 0,
    ) -> Dict[str, Any]:
        """Cierra bead exigiendo Proof-of-Work verificable (exit_code==0 y SHA-256 hex) y retorna desbloqueados."""
        if int(test_exit_code) != 0:
            raise ValueError("Cannot close bead: test_exit_code must be 0")
        clean_sha = str(evidence_sha256 or "").strip().lower()
        if not _HEX_EVIDENCE_RE.fullmatch(clean_sha):
            raise ValueError("Cannot close bead: valid hex evidence_sha256 required")
        clean_sum = str(summary or "").strip()
        if not clean_sum:
            raise ValueError("Cannot close bead: non-empty summary required")

        with self._lock:
            recs = self._load()
            if bead_id not in recs:
                raise BeadNotFoundError(f"Bead not found: {bead_id}")
            ready_before = {b["id"] for b in self._ready_from_recs(recs)}
            bead = recs[bead_id]
            if bead.get("status") in _RESOLVED_DEP_STATUSES:
                raise InvalidBeadTransitionError(f"Bead {bead_id} already {bead.get('status')}")
            bead["status"] = "closed"
            bead["owner_worker"] = None
            bead["lease_expires_at"] = None
            bead["evidence_sha256"] = clean_sha
            bead["close_summary"] = clean_sum
            bead["updated_at"] = _utc_now().isoformat()
            self._save(recs)
            ready_after = {b["id"] for b in self._ready_from_recs(recs)}
            return {
                "bead": dict(bead),
                "newly_unblocked": sorted(ready_after - ready_before),
            }

    def compact_closed(self, keep_recent: int = 20, digest_path: Optional[str] = None) -> Dict[str, Any]:
        """Aplica memory decay resumiendo cerrados antiguos hacia digest Markdown preservando integridad DAG."""
        dpath = Path(digest_path).resolve() if digest_path else (self.jsonl_path.parent / "beads_archive_digest.md")
        with self._lock:
            recs = self._load()
            closed_items = [b for b in recs.values() if b.get("status") == "closed"]
            closed_items.sort(key=lambda b: (str(b.get("updated_at", "")), str(b.get("id", ""))), reverse=True)
            keep_n = max(0, int(keep_recent))
            kept = closed_items[:keep_n]
            to_compact = closed_items[keep_n:]
            if not to_compact:
                return {"compacted_count": 0, "kept_closed": len(kept), "digest_path": str(dpath)}

            digest_lines = [f"## Compactación UTC {_utc_now().isoformat()} ({len(to_compact)} beads)"]
            now_iso = _utc_now().isoformat()
            for item in to_compact:
                summary_txt = str(item.get("close_summary") or "")
                digest_lines.append(
                    f"- `{item['id']}` ({item.get('kind')}) **{item.get('title')}** "
                    f"| ev=`{str(item.get('evidence_sha256') or '')[:12]}` | {summary_txt}"
                )
                item["status"] = "compacted"
                item["close_summary"] = summary_txt[:77] + ("..." if len(summary_txt) > 80 else "")
                item["updated_at"] = now_iso

            _atomic_append_text(dpath, "\n".join(digest_lines))
            self._save(recs)
            return {
                "compacted_count": len(to_compact),
                "kept_closed": len(kept),
                "digest_path": str(dpath),
            }

    def generate_session_handoff(self, bead_id: str, repo_root: Optional[str] = None) -> Dict[str, Any]:
        """Genera handoff acotado <= 250 BPE para ejecutar exactamente 1 tarea por sesión limpia."""
        with self._lock:
            recs = self._load()
            if bead_id not in recs:
                raise BeadNotFoundError(f"Bead not found: {bead_id}")
            bead = recs[bead_id]
            dep_evidence: List[str] = []
            for dep_id in bead.get("depends_on") or []:
                dep = recs.get(dep_id)
                if dep is None:
                    continue
                sha = str(dep.get("evidence_sha256") or "none")[:12]
                dep_evidence.append(f"{dep_id}:{sha}")

        notes: List[str] = []
        if repo_root:
            title_tokens = {t for t in re.findall(r"[a-z0-9]{3,}", str(bead["title"]).lower())}
            for rel in ("CONTEXT.md", ".out-of-scope/README.md"):
                p = Path(repo_root) / rel
                if not p.is_file():
                    continue
                for line in p.read_text(encoding="utf-8").splitlines():
                    st = line.strip()
                    if not st or st.startswith("#"):
                        continue
                    low = st.lower()
                    if any(tok in low for tok in title_tokens):
                        notes.append(st[:90])
                        if len(notes) >= 3:
                            break
                if len(notes) >= 3:
                    break

        def _render(note_slice: List[str]) -> str:
            parts = [
                f"[BEAD] {bead['id']} (P{bead.get('priority', 2)}/{bead.get('kind', 'task')}): {bead['title']}",
                f"[SPEC] {bead.get('spec_ref') or 'none'}",
                f"[DEPS] {', '.join(dep_evidence) if dep_evidence else 'none'}",
            ]
            if note_slice:
                parts.append("[CTX] " + " ; ".join(note_slice))
            return "\n".join(parts)

        prompt = _render(notes)
        while notes and estimate_bpe_tokens(prompt) > 250:
            notes.pop()
            prompt = _render(notes)

        bpe = estimate_bpe_tokens(prompt)
        if bpe > 250:
            # Acotar título manteniendo siempre ID, spec_ref y dep_evidence íntegros
            words = prompt.splitlines()
            lines_kept = [words[0][:90], words[1], words[2]]
            prompt = "\n".join(lines_kept)
            bpe = estimate_bpe_tokens(prompt)

        return {
            "bead_id": bead_id,
            "handoff_prompt": prompt,
            "bpe_tokens": bpe,
            "dep_evidence": dep_evidence,
        }
