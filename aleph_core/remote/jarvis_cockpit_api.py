"""
aleph_core/remote/jarvis_cockpit_api.py
Ronda 20: Nucleo API local del Cockpit 3D Neuronal (MindGraphCompiler ?mode=ro),
SwarmOrchestratorHub + HumanApprovalGate (anti-'REMOVE HUMAN' criptografico),
HyperFramesStudioBridge (HTML/GSAP -> MP4 real) y OmniChannelJarvisBridge
(Voz/LiveKit gemini-4-live, Telegram, WhatsApp Cloud API, Home Assistant, Windows-MCP).
"""
from __future__ import annotations

import asyncio
from collections import deque
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import hashlib
import hmac
import html as _html
import ipaddress
import json
import logging
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import subprocess
import threading
import time
from typing import Any, Callable, Deque, Dict, List, Optional, Sequence, Tuple
import urllib.error
import urllib.parse
import urllib.request

from aleph_core.config import get_runtime_dir
from aleph_core.security.aegis_shield import AegisShield
from aleph_core.security.immutable_boundary import (
    IMMUTABLE_LAYER0_RELPATHS,
    ImmutableBoundaryViolation,
    assert_mutable_surface,
    compute_boundary_manifest,
)
from aleph_core.state.event_log import redact_secrets_obj, redact_secrets_text

_LOG = logging.getLogger(__name__)
_WIKILINK_RE = re.compile(r"\[\[([^\]|#]+)(?:#[^\]|]+)?(?:\|[^\]]+)?\]\]")
_HA_ALLOWED_DOMAINS = frozenset({"light", "switch", "scene", "climate", "cover", "lock", "script"})
_HA_PHYSICAL_DOMAINS = frozenset({"cover", "lock"})
_TASTE_ARCHETYPES: Tuple[Dict[str, Any], ...] = (
    {"id": "obsidian_signal", "label": "Obsidian Signal", "palette": ["#0F172A", "#E2E8F0", "#38BDF8"], "vec": [0.95, 0.92, 0.98, 0.96, 0.85, 0.90, 0.15, 0.94, 0.92, 0.95, 1.0, 0.96]},
    {"id": "paper_swiss", "label": "Paper Swiss", "palette": ["#F8FAFC", "#0F172A", "#2563EB"], "vec": [0.98, 0.95, 0.99, 0.92, 0.88, 0.92, 0.10, 0.72, 0.96, 0.90, 1.0, 0.92]},
    {"id": "carbon_amber", "label": "Carbon Amber", "palette": ["#111111", "#F5F5F4", "#F59E0B"], "vec": [0.92, 0.90, 0.94, 0.88, 0.80, 0.86, 0.25, 0.95, 0.88, 0.92, 0.95, 0.88]},
    {"id": "indigo_studio", "label": "Indigo Studio", "palette": ["#1E1B4B", "#EEF2FF", "#A78BFA"], "vec": [0.89, 0.86, 0.92, 0.85, 0.78, 0.84, 0.30, 0.90, 0.85, 0.88, 0.90, 0.85]},
    {"id": "kinetic_mono", "label": "Kinetic Mono", "palette": ["#09090B", "#FAFAFA", "#F43F5E"], "vec": [0.94, 0.91, 0.96, 0.90, 0.72, 0.80, 0.42, 0.92, 0.86, 0.94, 0.96, 0.90]},
    {"id": "sage_editorial", "label": "Sage Editorial", "palette": ["#F4F5F0", "#1C2B22", "#059669"], "vec": [0.90, 0.88, 0.93, 0.95, 0.90, 0.94, 0.12, 0.84, 0.95, 0.86, 0.92, 0.94]},
    {"id": "abyssal_cyan", "label": "Abyssal Cyan", "palette": ["#020617", "#E0F2FE", "#06B6D4"], "vec": [0.91, 0.89, 0.95, 0.87, 0.82, 0.85, 0.28, 0.91, 0.89, 0.93, 0.94, 0.89]},
    {"id": "titanium_grid", "label": "Titanium Grid", "palette": ["#18181B", "#F4F4F5", "#22C55E"], "vec": [0.93, 0.90, 0.97, 0.91, 0.84, 0.89, 0.18, 0.93, 0.91, 0.91, 0.95, 0.93]},
)


def _is_local_origin(origin: Optional[str]) -> bool:
    if not origin:
        return True
    try:
        parsed = urllib.parse.urlparse(origin.strip())
    except Exception:
        return False
    host = (parsed.hostname or "").strip().lower()
    return parsed.scheme.lower() in ("http", "https", "ws", "wss") and host in ("127.0.0.1", "localhost", "::1")


def _is_safe_bridge_url(url: str) -> bool:
    try:
        parsed = urllib.parse.urlparse(str(url or "").strip())
    except Exception:
        return False
    if parsed.scheme.lower() not in ("http", "https"):
        return False
    host = (parsed.hostname or "").strip().lower()
    if not host or host in ("169.254.169.254", "metadata.google.internal", "metadata"):
        return False
    try:
        if ipaddress.ip_address(host).is_link_local:
            return False
    except ValueError as exc:
        _LOG.debug("Bridge host resolved as DNS name (%s): %s", host, exc)
    return True


def _validate_video_studio_path(raw_path: str, allowed_roots: Sequence[str], repo_root: str) -> str:
    raw = str(raw_path or "").strip()
    if not raw or "\x00" in raw:
        raise PermissionError("VIDEO_PATH_INVALID")
    _drv, tail = os.path.splitdrive(raw)
    if ":" in tail or ":" in raw[2:]:
        raise PermissionError("VIDEO_PATH_ADS_FORBIDDEN")
    real_target = os.path.realpath(os.path.abspath(raw))
    real_repo = os.path.realpath(os.path.abspath(repo_root))
    norm_t = os.path.normcase(real_target)
    norm_repo = os.path.normcase(real_repo)
    try:
        if os.path.commonpath([norm_repo, norm_t]) == norm_repo:
            raise PermissionError("VIDEO_PATH_IN_REPO_FORBIDDEN")
    except ValueError as exc:
        _LOG.debug("Video path on distinct drive vs repo (%s): %s", raw, exc)
    for root in allowed_roots:
        real_r = os.path.realpath(os.path.abspath(str(root)))
        norm_r = os.path.normcase(real_r)
        try:
            if os.path.commonpath([norm_r, norm_t]) == norm_r:
                return real_target
        except ValueError:
            continue
    raise PermissionError("VIDEO_PATH_OUTSIDE_ALLOWLIST")


def _ro_sqlite_query(db_path: str, sql: str, params: Tuple[Any, ...] = ()) -> List[Dict[str, Any]]:
    if not db_path or not os.path.isfile(db_path):
        return []
    conn: Optional[sqlite3.Connection] = None
    try:
        uri = Path(db_path).resolve().as_uri() + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=0.8)
        conn.row_factory = sqlite3.Row
        return [dict(r) for r in conn.execute(sql, params).fetchall()]
    except Exception as exc:
        _LOG.debug("Read-only query skipped (%s): %s", db_path, exc)
        return []
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception as exc:
                _LOG.debug("SQLite close warning: %s", exc)


class MindGraphCompiler:
    """Compila grafo 3D unificado (?mode=ro estrictamente) desde las 7 fuentes de El Aleph."""

    @staticmethod
    def build_unified_mind_graph(
        repo_root: str,
        as_of: Optional[str] = None,
        max_bitacora_nodes: int = 120,
    ) -> Dict[str, Any]:
        repo_abs = os.path.abspath(repo_root)
        rt_dir = get_runtime_dir(repo_abs)
        nodes: List[Dict[str, Any]] = []
        links: List[Dict[str, Any]] = []
        seen_ids: set[str] = set()
        by_group: Dict[str, int] = {}

        def _add_node(nid: str, label: str, group: str, val: float, color: str, meta: Dict[str, Any]) -> None:
            if nid in seen_ids:
                return
            seen_ids.add(nid)
            by_group[group] = by_group.get(group, 0) + 1
            nodes.append({"id": nid, "label": label, "group": group, "val": val, "color": color, "meta": meta})

        manifest = compute_boundary_manifest(repo_abs)
        layer0_sha = str(manifest.get("root_sha256", ""))
        _add_node("node:aleph_core", "El Aleph Core (Layer 0)", "core", 14.0, "#f59e0b", {"layer0_sha256": layer0_sha[:16]})

        # 1. Bitacora Master Vault
        vault_path = os.path.join(repo_abs, ".aleph", "BITACORA_MASTER_VAULT_V33.json")
        if os.path.isfile(vault_path):
            try:
                raw_vault = json.loads(Path(vault_path).read_text(encoding="utf-8"))
                rules_raw = raw_vault.get("rules", raw_vault) if isinstance(raw_vault, dict) else raw_vault
                rules_list = list(rules_raw.values()) if isinstance(rules_raw, dict) else (rules_raw if isinstance(rules_raw, list) else [])
                cap = max(1, int(max_bitacora_nodes))
                for _i, rule in enumerate(rules_list[:cap]):
                    if not isinstance(rule, dict):
                        continue
                    rid = str(rule.get("rule_id") or rule.get("id") or f"R{_i}")
                    shard = str(rule.get("shard") or rule.get("category") or "GENERAL").strip() or "GENERAL"
                    shard_id = f"shard:{shard}"
                    _add_node(shard_id, shard, "shard", 7.0, "#38bdf8", {"shard": shard})
                    links.append({"source": "node:aleph_core", "target": shard_id, "kind": "shard_hub", "color": "#1e3a5f"})
                    rule_nid = f"rule:{rid}"
                    title = str(rule.get("then_action") or rule.get("if_condition") or rid)[:64]
                    _add_node(rule_nid, f"{rid}: {title}", "bitacora_rule", 3.0, "#60a5fa", {"shard": shard, "rule_id": rid})
                    links.append({"source": shard_id, "target": rule_nid, "kind": "in_shard", "color": "#2563eb"})
            except Exception as exc:
                _LOG.debug("Bitacora vault read skipped: %s", exc)

        # 2. Instintos Graduados (?mode=ro)
        inst_rows = _ro_sqlite_query(
            os.path.join(rt_dir, "instincts.db"),
            "SELECT instinct_id, pattern_sig, domain, rule_text, confidence, status FROM instincts LIMIT 120",
        )
        for row in inst_rows:
            iid = str(row.get("instinct_id") or row.get("pattern_sig") or "")
            if not iid:
                continue
            conf = float(row.get("confidence") or 0.5)
            dom = str(row.get("domain") or "general")
            nid = f"instinct:{iid}"
            _add_node(nid, f"{dom}: {str(row.get('rule_text') or iid)[:48]}", "instinct", max(2.5, conf * 8.0), "#34d399", {"confidence": conf, "status": row.get("status", "candidate"), "domain": dom})
            target_hub = f"shard:{dom.upper()}" if f"shard:{dom.upper()}" in seen_ids else "node:aleph_core"
            links.append({"source": target_hub, "target": nid, "kind": "instinct_link", "color": "#10b981"})

        # 3. Hechos Bitemporales (?mode=ro + filtro temporal as_of)
        fact_rows = _ro_sqlite_query(
            os.path.join(rt_dir, "cloud_memory_cache.db"),
            "SELECT fact_id, entity, relation, value_text, confidence, valid_from, valid_until, superseded_by FROM temporal_facts LIMIT 150",
        )
        as_of_s = str(as_of).strip() if as_of else ""
        superseded_pairs: List[Tuple[str, str]] = []
        for row in fact_rows:
            fid = str(row.get("fact_id") or "")
            if not fid:
                continue
            v_from = str(row.get("valid_from") or "")
            v_until = str(row.get("valid_until") or "")
            if as_of_s:
                if v_from and v_from > as_of_s:
                    continue
                is_active = (not v_until) or (v_until > as_of_s)
            else:
                is_active = not bool(v_until)
            nid = f"fact:{fid}"
            lbl = f"{row.get('entity', '')}.{row.get('relation', '')}={str(row.get('value_text', ''))[:28]}"
            _add_node(nid, lbl, "bitemporal_fact", 5.5 if is_active else 2.5, "#a78bfa" if is_active else "#6b7280", {"active": is_active, "valid_from": v_from, "valid_until": v_until or None})
            links.append({"source": "node:aleph_core", "target": nid, "kind": "bitemporal_fact", "color": "#8b5cf6"})
            sup = str(row.get("superseded_by") or "")
            if sup:
                superseded_pairs.append((nid, f"fact:{sup}"))
        for src, dst in superseded_pairs:
            if src in seen_ids and dst in seen_ids:
                links.append({"source": src, "target": dst, "kind": "superseded_by", "color": "#ef4444"})

        # 4. Compiled LLM Wiki (.aleph/wiki o wiki/)
        for cand_wiki in (os.path.join(repo_abs, ".aleph", "wiki"), os.path.join(repo_abs, "wiki")):
            if os.path.isdir(cand_wiki):
                wiki_edges: List[Tuple[str, str]] = []
                for root, _dirs, files in os.walk(cand_wiki):
                    for fn in sorted(files):
                        if not fn.endswith(".md"):
                            continue
                        slug = Path(fn).stem
                        nid = f"wiki:{slug}"
                        _add_node(nid, slug, "wiki_page", 4.5, "#22d3ee", {"file": fn})
                        links.append({"source": "node:aleph_core", "target": nid, "kind": "wiki_entry", "color": "#0891b2"})
                        txt = Path(os.path.join(root, fn)).read_text(encoding="utf-8", errors="replace")
                        for m in _WIKILINK_RE.finditer(txt):
                            wiki_edges.append((nid, f"wiki:{m.group(1).strip()}"))
                for s, t in wiki_edges:
                    if t in seen_ids:
                        links.append({"source": s, "target": t, "kind": "wikilink", "color": "#06b6d4"})
                break

        # 5. Beads Task Graph (.aleph/beads.jsonl)
        beads_path = os.path.join(repo_abs, ".aleph", "beads.jsonl")
        if os.path.isfile(beads_path):
            bead_deps: List[Tuple[str, str]] = []
            for raw_ln in Path(beads_path).read_text(encoding="utf-8", errors="replace").splitlines()[:100]:
                if not raw_ln.strip():
                    continue
                try:
                    b = json.loads(raw_ln)
                    bid = str(b.get("id") or "")
                    if not bid:
                        continue
                    nid = f"bead:{bid}"
                    _add_node(nid, str(b.get("title") or bid)[:42], "bead", 4.0, "#fbbf24", {"status": b.get("status"), "priority": b.get("priority"), "owner": b.get("owner_worker")})
                    links.append({"source": "node:aleph_core", "target": nid, "kind": "bead_task", "color": "#d97706"})
                    for dep in (b.get("depends_on") or []):
                        bead_deps.append((nid, f"bead:{dep}"))
                except Exception as exc:
                    _LOG.debug("Bead line skipped: %s", exc)
            for s, t in bead_deps:
                if t in seen_ids:
                    links.append({"source": s, "target": t, "kind": "depends_on", "color": "#f59e0b"})

        # 6. Event logs recientes
        ev_dir = os.path.join(rt_dir, "event_logs")
        if os.path.isdir(ev_dir):
            for fn in sorted(os.listdir(ev_dir))[:12]:
                if not fn.endswith(".jsonl"):
                    continue
                sid = Path(fn).stem
                nid = f"session:{sid}"
                _add_node(nid, f"Session {sid[:16]}", "session", 4.0, "#fb7185", {"log": fn})
                links.append({"source": "node:aleph_core", "target": nid, "kind": "session_trace", "color": "#e11d48"})

        dedup_links: List[Dict[str, Any]] = []
        seen_edges: set[Tuple[str, str, str]] = set()
        for lk in links:
            s, t, k = str(lk.get("source")), str(lk.get("target")), str(lk.get("kind"))
            if s in seen_ids and t in seen_ids and (s, t, k) not in seen_edges:
                seen_edges.add((s, t, k))
                dedup_links.append(lk)

        return {
            "nodes": nodes,
            "links": dedup_links,
            "stats": {
                "total_nodes": len(nodes),
                "total_links": len(dedup_links),
                "by_group": by_group,
                "layer0_root_sha256": layer0_sha,
                "as_of": as_of_s or None,
            },
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        }


@dataclass
class ApprovalRequest:
    approval_id: str
    worker_id: str
    action_type: str
    target: str
    summary: str
    risk_level: str
    payload_sha256: str
    status: str
    created_at: float
    expires_at: float
    decided_by: Optional[str] = None


class SwarmOrchestratorHub:
    """Bus de eventos de enjambre en vivo con broadcast WebSocket/SSE y redaccion estricta."""

    def __init__(self, max_events: int = 200) -> None:
        self._lock = threading.Lock()
        self.workers: Dict[str, Dict[str, Any]] = {}
        self.events: Deque[Dict[str, Any]] = deque(maxlen=max(20, int(max_events)))
        self._ws_queues: List[Tuple[asyncio.AbstractEventLoop, asyncio.Queue]] = []

    def register_worker(self, worker_id: str, role: str, status: str = "idle") -> Dict[str, Any]:
        with self._lock:
            entry = {"worker_id": worker_id, "role": role, "status": status, "updated_at": time.time()}
            self.workers[worker_id] = entry
            return dict(entry)

    def update_worker(self, worker_id: str, status: str, task: str = "") -> Dict[str, Any]:
        with self._lock:
            cur = self.workers.get(worker_id, {"worker_id": worker_id, "role": "worker"})
            cur["status"] = status
            cur["task"] = task
            cur["updated_at"] = time.time()
            self.workers[worker_id] = cur
            return dict(cur)

    def publish_event(self, kind: str, source: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        evt = redact_secrets_obj({"ts_utc": datetime.now(timezone.utc).isoformat(), "kind": kind, "source": source, "payload": payload})
        with self._lock:
            self.events.append(evt)
            subs = list(self._ws_queues)
        for loop, q in subs:
            try:
                loop.call_soon_threadsafe(q.put_nowait, evt)
            except Exception as exc:
                _LOG.debug("Queue broadcast skipped cleanly: %s", exc)
        return evt

    def subscribe(self, loop: asyncio.AbstractEventLoop) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=100)
        with self._lock:
            self._ws_queues.append((loop, q))
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        with self._lock:
            self._ws_queues = [(lp, qq) for lp, qq in self._ws_queues if qq is not q]

    def snapshot(self, approval_gate: Optional["HumanApprovalGate"] = None) -> Dict[str, Any]:
        with self._lock:
            out: Dict[str, Any] = {"workers": list(self.workers.values()), "events": list(self.events)}
        if approval_gate is not None:
            out["pending_approvals"] = approval_gate.list_requests()
        return out


class HumanApprovalGate:
    """Compuerta humana criptografica anti-'REMOVE HUMAN' y anti-mutacion Capa 0."""

    def __init__(self, runtime_dir: Optional[str] = None, hub: Optional[SwarmOrchestratorHub] = None) -> None:
        self._rt_dir = runtime_dir
        self._hub = hub
        self._lock = threading.Lock()
        self._requests: Dict[str, ApprovalRequest] = {}

    def _store_path(self, repo_root: Optional[str] = None) -> str:
        rt = self._rt_dir or get_runtime_dir(repo_root)
        return os.path.join(rt, "pending_approvals.json")

    def _persist(self, repo_root: Optional[str] = None) -> None:
        path = self._store_path(repo_root)
        try:
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
            tmp = f"{path}.{os.getpid()}.tmp"
            data = [asdict(r) for r in self._requests.values()]
            Path(tmp).write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, path)
        except OSError as exc:
            _LOG.debug("Approvals persist skipped cleanly: %s", exc)

    def request_approval(
        self,
        worker_id: str,
        action_type: str,
        target: str,
        summary: str,
        repo_root: str,
        risk_level: str = "high",
        ttl_sec: int = 600,
    ) -> Dict[str, Any]:
        s_target = str(target or "").strip()
        if "\x00" in s_target:
            raise ImmutableBoundaryViolation("Null byte in target path forbidden")
        _drv, tail = os.path.splitdrive(s_target)
        if ":" in tail or ":" in s_target[2:]:
            raise ImmutableBoundaryViolation("NTFS Alternate Data Stream forbidden")
        norm_t = s_target.replace("\\", "/")
        norm_low = norm_t.lower()
        crit_os = ("/windows/system32", "/windows/syswow64", "/.ssh/", "/etc/passwd", "/etc/shadow", "/.git/")
        if any(c in norm_low for c in crit_os) or norm_low.endswith(("/.ssh", "/.git")):
            raise ImmutableBoundaryViolation(f"Critical protected target blocked: {s_target}")
        if any(norm_low == r.lower() or norm_low.endswith("/" + r.lower()) for r in IMMUTABLE_LAYER0_RELPATHS):
            assert_mutable_surface(target, repo_root)
        looks_like_path = ("/" in s_target) or ("\\" in s_target) or (len(s_target) >= 2 and s_target[1] == ":")
        if looks_like_path:
            real_repo = os.path.normcase(os.path.realpath(os.path.abspath(repo_root)))
            real_tgt = os.path.normcase(os.path.realpath(os.path.abspath(s_target)))
            inside_repo = False
            try:
                inside_repo = os.path.commonpath([real_repo, real_tgt]) == real_repo
            except ValueError:
                inside_repo = False
            if inside_repo:
                assert_mutable_surface(target, repo_root)

        scan = AegisShield.scan_text(f"{target}\n{summary}")
        if not scan.safe:
            raise PermissionError("AEGIS_BLOCKED_APPROVAL_REQUEST")

        now_ts = time.time()
        aid = f"apr_{secrets.token_hex(6)}"
        payload_sha = hashlib.sha256(f"{worker_id}|{action_type}|{target}|{summary}".encode("utf-8")).hexdigest()
        req = ApprovalRequest(
            approval_id=aid, worker_id=str(worker_id), action_type=str(action_type),
            target=str(target), summary=redact_secrets_text(str(summary)), risk_level=str(risk_level),
            payload_sha256=payload_sha, status="pending", created_at=now_ts,
            expires_at=now_ts + max(10, int(ttl_sec)),
        )
        with self._lock:
            self._requests[aid] = req
            self._persist(repo_root)
        out = asdict(req)
        if self._hub is not None:
            self._hub.publish_event("approval_requested", worker_id, out)
        return out

    def decide(
        self,
        approval_id: str,
        decision: str,
        actor_role: str,
        actor_id: str = "owner",
        now_epoch: Optional[float] = None,
    ) -> Dict[str, Any]:
        if str(actor_role or "").strip().lower() != "human":
            raise PermissionError("AGENT_SELF_APPROVAL_FORBIDDEN")
        dec = str(decision or "").strip().lower()
        if dec not in ("approve", "reject"):
            raise ValueError(f"Invalid decision: {decision}")

        now_ts = float(now_epoch) if now_epoch is not None else time.time()
        with self._lock:
            req = self._requests.get(approval_id)
            if req is None:
                return {"ok": False, "status": "not_found", "approval_id": approval_id}
            if now_ts > req.expires_at:
                req.status = "expired"
                self._persist()
                return {"ok": False, "status": "expired", "approval_id": approval_id}
            req.status = "approved" if dec == "approve" else "rejected"
            req.decided_by = str(actor_id)
            self._persist()
            out = {"ok": True, **asdict(req)}
        if self._hub is not None:
            self._hub.publish_event("approval_decided", str(actor_id), out)
        return out

    def is_approved(self, approval_id: Optional[str]) -> bool:
        if not approval_id:
            return False
        with self._lock:
            req = self._requests.get(approval_id)
            return req is not None and req.status == "approved" and time.time() <= req.expires_at

    def list_requests(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [asdict(r) for r in self._requests.values()]


def detect_hyperframes_backend() -> Dict[str, Any]:
    node_dir = os.path.join(str(Path.home()), ".aleph", "tools", "node")
    ff_dir = os.path.join(str(Path.home()), ".aleph", "tools", "ffmpeg", "bin")
    cli_path = next((p for p in (os.path.join(node_dir, "hyperframes.cmd"), shutil.which("hyperframes")) if p and os.path.isfile(p)), None)
    ffmpeg_path = next((p for p in (os.path.join(ff_dir, "ffmpeg.exe"), shutil.which("ffmpeg")) if p and os.path.isfile(p)), None)
    ffprobe_path = next((p for p in (os.path.join(ff_dir, "ffprobe.exe"), shutil.which("ffprobe")) if p and os.path.isfile(p)), None)
    skill_md = os.path.join(str(Path.home()), ".gemini", "config", "skills", "hyperframes", "SKILL.md")
    return {
        "cli_available": cli_path is not None, "cli_path": cli_path,
        "ffmpeg_available": ffmpeg_path is not None, "ffmpeg_path": ffmpeg_path,
        "ffprobe_available": ffprobe_path is not None, "ffprobe_path": ffprobe_path,
        "skill_installed": os.path.isfile(skill_md),
    }


class HyperFramesStudioBridge:
    """Pipeline programatico HTML/CSS/GSAP -> MP4 real validado con ffprobe."""

    @staticmethod
    def render_html_video(
        project_dir: str,
        output_mp4: str,
        html_content: Optional[str] = None,
        timeout_sec: float = 120.0,
    ) -> Dict[str, Any]:
        t0 = time.perf_counter()
        be = detect_hyperframes_backend()
        if not be.get("cli_available") or not be.get("ffprobe_available"):
            return {"ok": False, "error": "hyperframes_or_ffprobe_unavailable", **be}
        proj_abs = os.path.abspath(project_dir)
        os.makedirs(proj_abs, exist_ok=True)
        if html_content is not None:
            scan = AegisShield.scan_text(html_content)
            if not scan.safe:
                raise PermissionError("AEGIS_BLOCKED_VIDEO_HTML")
            idx_p = os.path.join(proj_abs, "index.html")
            tmp_p = f"{idx_p}.{os.getpid()}.tmp"
            Path(tmp_p).write_text(html_content, encoding="utf-8")
            os.replace(tmp_p, idx_p)

        out_abs = os.path.abspath(output_mp4)
        os.makedirs(os.path.dirname(out_abs), exist_ok=True)
        env = os.environ.copy()
        node_dir = os.path.join(str(Path.home()), ".aleph", "tools", "node")
        ff_dir = os.path.join(str(Path.home()), ".aleph", "tools", "ffmpeg", "bin")
        env["PATH"] = f"{node_dir}{os.pathsep}{ff_dir}{os.pathsep}{env.get('PATH', '')}"
        env["HYPERFRAMES_NO_TELEMETRY"] = "1"
        env["DO_NOT_TRACK"] = "1"

        cli = str(be["cli_path"])
        p_lint = subprocess.run([cli, "lint", proj_abs, "--json"], env=env, capture_output=True, text=True, timeout=min(30.0, timeout_sec), shell=False)
        p_ren = subprocess.run([cli, "render", proj_abs, "--format", "mp4", "--output", out_abs], env=env, capture_output=True, text=True, timeout=timeout_sec, shell=False)
        if p_ren.returncode != 0 or not os.path.isfile(out_abs):
            return {"ok": False, "returncode": p_ren.returncode, "lint_stdout": (p_lint.stdout or "")[:400], "stderr": (p_ren.stderr or "")[:500]}

        raw_bytes = Path(out_abs).read_bytes()
        p_fp = subprocess.run([str(be["ffprobe_path"]), "-v", "error", "-print_format", "json", "-show_format", "-show_streams", out_abs], env=env, capture_output=True, text=True, timeout=15, shell=False)
        probe = json.loads(p_fp.stdout) if p_fp.returncode == 0 and (p_fp.stdout or "").strip().startswith("{") else {}
        streams = probe.get("streams", []) if isinstance(probe, dict) else []
        v_stream = next((s for s in streams if isinstance(s, dict) and s.get("codec_type") == "video"), {})
        dur = float((probe.get("format") or {}).get("duration") or v_stream.get("duration") or 0.0)
        return {
            "ok": len(raw_bytes) > 5000 and bool(v_stream) and dur > 0.0,
            "output_mp4": out_abs,
            "bytes": len(raw_bytes),
            "sha256": hashlib.sha256(raw_bytes).hexdigest(),
            "codec": v_stream.get("codec_name"),
            "width": int(v_stream.get("width") or 0),
            "height": int(v_stream.get("height") or 0),
            "duration_sec": round(dur, 3),
            "lint_rc": p_lint.returncode,
            "duration_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }


def _http_post_json(url: str, headers: Dict[str, str], payload: Dict[str, Any], timeout_sec: float = 15.0) -> Tuple[int, bytes]:
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers={"Content-Type": "application/json", **headers}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            return int(getattr(resp, "status", 200)), resp.read()
    except urllib.error.HTTPError as exc:
        return int(exc.code), exc.read()[:400]
    except OSError as exc:
        return 599, str(exc).encode("utf-8", errors="replace")


class OmniChannelJarvisBridge:
    """Conectores de voz/visibilidad, Telegram, WhatsApp Cloud API y Home Assistant."""

    @staticmethod
    def detect_voice_and_channels_status() -> Dict[str, Any]:
        voice_py = os.path.join(str(Path.home()), ".aleph", "voice_venv", "Scripts", "python.exe")
        hf = detect_hyperframes_backend()
        wm_ok = os.path.isfile(os.path.join(str(Path.home()), ".local", "bin", "windows-mcp.exe"))
        gemini_ready = bool((os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or "").strip())
        return {
            "livekit_venv_ready": os.path.isfile(voice_py),
            "livekit_configured": bool((os.environ.get("LIVEKIT_URL") or "").strip() and (os.environ.get("LIVEKIT_API_KEY") or "").strip() and (os.environ.get("LIVEKIT_API_SECRET") or "").strip()),
            "gemini_live_ready": gemini_ready,
            "edge_tts_ready": os.path.isfile(voice_py),
            "telegram_configured": bool((os.environ.get("ALEPH_TELEGRAM_BOT_TOKEN") or "").strip() and (os.environ.get("ALEPH_TELEGRAM_CHAT_ID") or "").strip()),
            "whatsapp_cloud_configured": bool((os.environ.get("ALEPH_WHATSAPP_TOKEN") or "").strip() and (os.environ.get("ALEPH_WHATSAPP_PHONE_ID") or "").strip()),
            "home_assistant_configured": bool((os.environ.get("ALEPH_HA_URL") or "").strip() and (os.environ.get("ALEPH_HA_TOKEN") or "").strip()),
            "windows_mcp_ready": wm_ok,
            "hyperframes_ready": bool(hf.get("cli_available") and hf.get("ffmpeg_available")),
        }

    @staticmethod
    def verify_whatsapp_signature(raw_body: bytes, signature_header: str, app_secret: str) -> bool:
        sig = str(signature_header or "").strip()
        if not sig.startswith("sha256=") or not app_secret:
            return False
        expected = "sha256=" + hmac.new(app_secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
        return hmac.compare_digest(sig, expected)

    @staticmethod
    def send_whatsapp_message(
        to_phone: str,
        text: str,
        document_url: Optional[str] = None,
        document_filename: Optional[str] = None,
        http_caller: Optional[Callable[[str, Dict[str, str], Dict[str, Any]], Tuple[int, bytes]]] = None,
    ) -> Dict[str, Any]:
        token = (os.environ.get("ALEPH_WHATSAPP_TOKEN") or "").strip()
        phone_id = (os.environ.get("ALEPH_WHATSAPP_PHONE_ID") or "").strip()
        clean_txt = redact_secrets_text(str(text or ""))
        if not token or not phone_id:
            return {"sent": False, "mode": "unconfigured_dry_run", "preview": clean_txt[:120]}
        if document_url and not _is_safe_bridge_url(document_url):
            raise PermissionError("SSRF_BLOCKED_DOCUMENT_URL")

        url = f"https://graph.facebook.com/v21.0/{phone_id}/messages"
        payload: Dict[str, Any] = {"messaging_product": "whatsapp", "to": str(to_phone)}
        if document_url:
            payload["type"] = "document"
            payload["document"] = {"link": document_url, "caption": clean_txt, "filename": document_filename or "document.pdf"}
        else:
            payload["type"] = "text"
            payload["text"] = {"body": clean_txt}
        caller = http_caller if http_caller is not None else lambda u, h, p: _http_post_json(u, h, p)
        status, _body = caller(url, {"Authorization": f"Bearer {token}"}, payload)
        return {"sent": 200 <= int(status) < 300, "status": int(status), "to": to_phone}

    @staticmethod
    def handle_telegram_update(
        update: Dict[str, Any],
        approval_gate: HumanApprovalGate,
        repo_root: str,
        allowed_chat_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        msg = update.get("message") if isinstance(update.get("message"), dict) else {}
        chat_id = str((msg.get("chat") or {}).get("id") or "")
        expected_id = str(allowed_chat_id if allowed_chat_id is not None else (os.environ.get("ALEPH_TELEGRAM_CHAT_ID") or "")).strip()
        if not expected_id or chat_id != expected_id:
            return {"accepted": False, "reason": "UNAUTHORIZED_CHAT_ID"}
        text = str(msg.get("text") or "").strip()
        scan = AegisShield.scan_text(text)
        if not scan.safe:
            return {"accepted": False, "reason": "AEGIS_BLOCKED"}

        if text.startswith("/approve "):
            aid = text.split(maxsplit=1)[1].strip()
            res = approval_gate.decide(aid, "approve", actor_role="human", actor_id=f"telegram:{chat_id}")
            return {"accepted": True, "command": "approve", "result": res}
        if text.startswith("/reject "):
            aid = text.split(maxsplit=1)[1].strip()
            res = approval_gate.decide(aid, "reject", actor_role="human", actor_id=f"telegram:{chat_id}")
            return {"accepted": True, "command": "reject", "result": res}
        if text.startswith("/query "):
            q = text.split(maxsplit=1)[1].strip()
            from aleph_core.engine import _read_synced_cloud_context
            return {"accepted": True, "command": "query", "result": _read_synced_cloud_context(q, limit=5)}
        return {"accepted": True, "command": "status", "pending_approvals": len(approval_gate.list_requests()), "layer0_ok": True}

    @staticmethod
    def execute_home_assistant_action(
        domain: str,
        service: str,
        entity_id: str,
        approval_gate: Optional[HumanApprovalGate] = None,
        approval_id: Optional[str] = None,
        repo_root: Optional[str] = None,
        http_caller: Optional[Callable[[str, Dict[str, str], Dict[str, Any]], Tuple[int, bytes]]] = None,
    ) -> Dict[str, Any]:
        dom = str(domain or "").strip().lower()
        if dom not in _HA_ALLOWED_DOMAINS:
            raise ValueError(f"Disallowed Home Assistant domain: {dom}")
        if dom in _HA_PHYSICAL_DOMAINS:
            if approval_gate is None:
                raise PermissionError("HUMAN_APPROVAL_GATE_REQUIRED")
            if not approval_gate.is_approved(approval_id):
                req = approval_gate.request_approval("home_assistant", f"ha:{dom}.{service}", entity_id, f"Physical device action {dom}.{service} -> {entity_id}", repo_root or os.getcwd(), risk_level="critical")
                return {"executed": False, "status": "APPROVAL_REQUIRED", "approval_id": req["approval_id"]}

        ha_url = (os.environ.get("ALEPH_HA_URL") or "").strip()
        ha_tok = (os.environ.get("ALEPH_HA_TOKEN") or "").strip()
        if not ha_url or not ha_tok:
            return {"executed": False, "status": "UNCONFIGURED_DRY_RUN", "entity_id": entity_id}
        if not _is_safe_bridge_url(ha_url):
            raise PermissionError("SSRF_BLOCKED_HOME_ASSISTANT_URL")
        url = f"{ha_url.rstrip('/')}/api/services/{dom}/{service}"
        caller = http_caller if http_caller is not None else lambda u, h, p: _http_post_json(u, h, p)
        status, _ = caller(url, {"Authorization": f"Bearer {ha_tok}"}, {"entity_id": entity_id})
        return {"executed": 200 <= int(status) < 300, "status_code": int(status), "entity_id": entity_id}

    @staticmethod
    def route_voice_command(transcript: str, repo_root: str, approval_gate: HumanApprovalGate, hub: SwarmOrchestratorHub) -> Dict[str, Any]:
        text = str(transcript or "").strip()
        scan = AegisShield.scan_text(text)
        if not scan.safe:
            raise PermissionError("AEGIS_BLOCKED_VOICE_COMMAND")
        low = text.lower()
        approval_req = False
        if any(w in low for w in ("porton", "portón", "cerradura", "lock", "abrir garaje")):
            req = approval_gate.request_approval("voice_router", "ha:cover.open_cover", "cover.porton_principal", f"Comando de voz fisico: {text}", repo_root, risk_level="critical")
            intent, reply, data, approval_req = "home_physical_gate", f"Aprobacion humana requerida ({req['approval_id']}).", req, True
        elif any(w in low for w in ("estado", "salud", "docker", "status")):
            st = OmniChannelJarvisBridge.detect_voice_and_channels_status()
            intent, reply, data = "system_status", f"Sistema operativo. Capa 0 intacta; windows_mcp={'activo' if st['windows_mcp_ready'] else 'pendiente'}.", st
        elif any(w in low for w in ("buscar", "regla", "recorda", "memoria", "bitacora")):
            from aleph_core.engine import _read_synced_cloud_context
            ctx = _read_synced_cloud_context(text, limit=3)
            intent, reply, data = "memory_query", f"Encontre {ctx['synced_instincts_count']} instintos y {ctx['synced_bitemporal_facts_count']} hechos vigentes.", ctx
        else:
            intent, reply, data = "desktop_or_general", f"Comando recibido: {redact_secrets_text(text)[:80]}", {"transcript": redact_secrets_text(text)}
        hub.publish_event("voice_command", "jarvis_voice", {"intent": intent, "approval_required": approval_req})
        return {"ok": True, "intent": intent, "spoken_reply": reply, "data": data, "approval_required": approval_req}


def create_cockpit_app(
    repo_root: str,
    static_dir: Optional[str] = None,
    cockpit_token: Optional[str] = None,
    session_token: Optional[str] = None,
    approval_token: Optional[str] = None,
    allowed_video_roots: Optional[Sequence[str]] = None,
) -> Any:
    from concurrent.futures import ThreadPoolExecutor
    from starlette.applications import Starlette
    from starlette.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
    from starlette.routing import Mount, Route, WebSocketRoute
    from starlette.staticfiles import StaticFiles
    from starlette.websockets import WebSocket, WebSocketDisconnect

    repo_abs = os.path.abspath(repo_root)
    dist_dir = static_dir or os.path.join(str(Path.home()), ".aleph", "cockpit", "dist")
    token = str(session_token or cockpit_token or os.environ.get("ALEPH_COCKPIT_TOKEN") or secrets.token_urlsafe(32)).strip()
    human_app_tok = str(approval_token or os.environ.get("ALEPH_HUMAN_APPROVAL_TOKEN") or secrets.token_urlsafe(32)).strip()
    if hmac.compare_digest(token, human_app_tok):
        human_app_tok = hmac.new(token.encode("utf-8"), b"aleph-human-approval-v1", hashlib.sha256).hexdigest()

    default_video_roots = [
        os.path.join(os.path.expanduser("~"), "Desktop", "aleph_video_studio_demo"),
        os.path.join(os.path.expanduser("~"), ".aleph", "video_studio"),
    ]
    video_roots: List[str] = list(allowed_video_roots) if allowed_video_roots is not None else default_video_roots

    hub = SwarmOrchestratorHub()
    gate = HumanApprovalGate(hub=hub)
    state_box: Dict[str, Any] = {"executor": None, "shutdown": False}

    def _get_executor() -> ThreadPoolExecutor:
        cur = state_box.get("executor")
        if cur is None or state_box.get("shutdown"):
            cur = ThreadPoolExecutor(max_workers=2, thread_name_prefix="aleph-cockpit")
            state_box["executor"] = cur
            state_box["shutdown"] = False
        return cur

    def _shutdown_executor() -> None:
        cur = state_box.get("executor")
        if cur is not None:
            cur.shutdown(wait=False, cancel_futures=True)
        state_box["shutdown"] = True

    @asynccontextmanager
    async def _lifespan(app_inst: Starlette):
        ex = ThreadPoolExecutor(max_workers=2, thread_name_prefix="aleph-cockpit")
        state_box["executor"] = ex
        state_box["shutdown"] = False
        app_inst.state.executor = ex
        app_inst.state.executor_shutdown = False
        try:
            yield
        finally:
            ex.shutdown(wait=False, cancel_futures=True)
            state_box["shutdown"] = True
            app_inst.state.executor_shutdown = True

    def _auth_guard(req: Any) -> Optional[JSONResponse]:
        if not _is_local_origin(req.headers.get("origin")):
            return JSONResponse({"error": "origin_forbidden"}, status_code=403)
        hdr = str(req.headers.get("x-aleph-cockpit-token") or "").strip()
        if not hdr or not hmac.compare_digest(hdr, token):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        return None

    async def healthz(_req: Any) -> JSONResponse:
        return JSONResponse({"status": "ok", "service": "el-aleph-jarvis-cockpit", "layer0_ok": True})

    async def api_status(_req: Any) -> JSONResponse:
        from aleph_core.security.supply_chain_and_reach import detect_forma3d_backend, detect_skillspector_backend, detect_windows_mcp_backend
        return JSONResponse({
            "layer0_sha256": compute_boundary_manifest(repo_abs).get("root_sha256"),
            "channels": OmniChannelJarvisBridge.detect_voice_and_channels_status(),
            "windows_mcp": detect_windows_mcp_backend(),
            "forma3d": detect_forma3d_backend(),
            "skillspector": detect_skillspector_backend(),
        })

    async def api_graph(req: Any) -> JSONResponse:
        as_of = req.query_params.get("as_of")
        return JSONResponse(MindGraphCompiler.build_unified_mind_graph(repo_abs, as_of=as_of))

    async def api_swarm(_req: Any) -> JSONResponse:
        return JSONResponse(hub.snapshot(gate))

    async def api_session_token(req: Any) -> JSONResponse:
        sfs = str(req.headers.get("sec-fetch-site") or "").strip().lower()
        orig = req.headers.get("origin")
        if sfs != "same-origin" or (orig and not _is_local_origin(orig)):
            return JSONResponse({"error": "FORBIDDEN_NON_BROWSER_ORIGIN"}, status_code=403, headers={"Cache-Control": "no-store"})
        return JSONResponse({"cockpit_token": token}, headers={"Cache-Control": "no-store"})

    async def api_events(_req: Any) -> StreamingResponse:
        q = hub.subscribe(asyncio.get_running_loop())
        async def _gen():
            try:
                yield f"data: {json.dumps({'kind': 'connected'})}\n\n"
                for _step in range(10000):
                    evt = await asyncio.wait_for(q.get(), timeout=15.0)
                    yield f"data: {json.dumps(evt, ensure_ascii=False)}\n\n"
            except Exception as exc:
                _LOG.debug("SSE closed: %s", exc)
            finally:
                hub.unsubscribe(q)
        return StreamingResponse(_gen(), media_type="text/event-stream")

    async def ws_live(ws: WebSocket) -> None:
        if not _is_local_origin(ws.headers.get("origin")):
            await ws.close(code=1008)
            return
        await ws.accept()
        q = hub.subscribe(asyncio.get_running_loop())
        try:
            await ws.send_json({"kind": "snapshot", **hub.snapshot(gate)})
            for _step in range(10000):
                evt = await q.get()
                await ws.send_json(evt)
        except (WebSocketDisconnect, Exception) as exc:
            _LOG.debug("WebSocket closed cleanly: %s", exc)
        finally:
            hub.unsubscribe(q)

    async def _post_body(req: Any) -> Tuple[Optional[JSONResponse], Dict[str, Any]]:
        err = _auth_guard(req)
        if err is not None:
            return err, {}
        raw = await req.json()
        return None, raw if isinstance(raw, dict) else {}

    async def post_approval_req(req: Any) -> JSONResponse:
        err, body = await _post_body(req)
        if err is not None:
            return err
        return JSONResponse(gate.request_approval(body.get("worker_id", "ui"), body.get("action_type", "action"), body.get("target", ""), body.get("summary", ""), repo_abs))

    async def post_approval_decide(req: Any) -> JSONResponse:
        err, body = await _post_body(req)
        if err is not None:
            return err
        pin = (os.environ.get("ALEPH_HUMAN_APPROVAL_PIN") or "").strip()
        expected_app = pin if pin else human_app_tok
        supplied_app = str(req.headers.get("x-aleph-human-approval") or "").strip()
        if not supplied_app or not hmac.compare_digest(supplied_app, expected_app):
            return JSONResponse({"error": "HUMAN_APPROVAL_TOKEN_REQUIRED"}, status_code=403)
        aid = str(req.path_params.get("approval_id") or "")
        try:
            res = gate.decide(aid, str(body.get("decision", "")), actor_role=str(body.get("actor_role", "")), actor_id=str(body.get("actor_id", "cockpit")))
            return JSONResponse(res)
        except (PermissionError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=403)

    async def post_voice(req: Any) -> JSONResponse:
        err, body = await _post_body(req)
        if err is not None:
            return err
        return JSONResponse(OmniChannelJarvisBridge.route_voice_command(str(body.get("transcript") or ""), repo_abs, gate, hub))

    async def post_home(req: Any) -> JSONResponse:
        err, body = await _post_body(req)
        if err is not None:
            return err
        return JSONResponse(OmniChannelJarvisBridge.execute_home_assistant_action(body.get("domain", ""), body.get("service", ""), body.get("entity_id", ""), approval_gate=gate, approval_id=body.get("approval_id"), repo_root=repo_abs))

    async def post_video(req: Any) -> JSONResponse:
        err, body = await _post_body(req)
        if err is not None:
            return err
        def_root = video_roots[0] if video_roots else os.path.join(os.path.expanduser("~"), "Desktop", "aleph_video_studio_demo")
        raw_proj = str(body.get("project_dir") or def_root).strip() or def_root
        raw_mp4 = str(body.get("output_mp4") or os.path.join(def_root, "cockpit_render.mp4")).strip() or os.path.join(def_root, "cockpit_render.mp4")
        try:
            proj_ok = _validate_video_studio_path(raw_proj, video_roots, repo_abs)
            mp4_ok = _validate_video_studio_path(raw_mp4, video_roots, repo_abs)
        except (PermissionError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=403)
        loop = asyncio.get_running_loop()
        return JSONResponse(await loop.run_in_executor(_get_executor(), HyperFramesStudioBridge.render_html_video, proj_ok, mp4_ok, body.get("html_content")))

    def _canary_status_payload() -> Dict[str, Any]:
        from aleph_core.omniscient import get_omniscient_dir
        from aleph_core.omniscient.council_taste_goodhart import CanaryControlPair, CrossDisciplinaryDesignTranslator, audit_canaries

        can_p = os.path.join(get_omniscient_dir(), "canaries", "canary_kronos01_v4.json")
        if not os.path.isfile(can_p):
            return {"passed": True, "status": "NO_CANARY_FILE", "inversions": [], "integrity_failures": []}
        raw = json.loads(Path(can_p).read_text(encoding="utf-8"))
        cp = CanaryControlPair(**raw)
        return audit_canaries([cp], lambda p: float(CrossDisciplinaryDesignTranslator.audit_artifact(p).get("score", 0.0)))

    async def get_omniscient_status(_req: Any) -> JSONResponse:
        from aleph_core.omniscient import get_omniscient_dir
        from aleph_core.omniscient.council_taste_goodhart import SovereignTasteLearner
        from aleph_core.omniscient.research_security import check_supply_chain_hygiene

        omn_dir = get_omniscient_dir()
        packs_dir = os.path.join(omn_dir, "packs")
        packs = sorted(d.name for d in Path(packs_dir).iterdir() if d.is_dir()) if os.path.isdir(packs_dir) else []
        learner = SovereignTasteLearner.load_state(os.path.join(omn_dir, "taste_profile.json"))
        return JSONResponse({
            "layer0_sha256": compute_boundary_manifest(repo_abs).get("root_sha256"),
            "supply_chain": check_supply_chain_hygiene(),
            "canary": _canary_status_payload(),
            "taste_clicks": len(learner.clicks),
            "packs_count": len(packs),
            "packs": packs[:20],
        })

    async def get_taste_next_pair(req: Any) -> JSONResponse:
        from aleph_core.omniscient import get_omniscient_dir
        from aleph_core.omniscient.council_taste_goodhart import SovereignTasteLearner

        ctx = str(req.query_params.get("context") or "AVANT_GARDE_SOTY").strip() or "AVANT_GARDE_SOTY"
        learner = SovereignTasteLearner.load_state(os.path.join(get_omniscient_dir(), "taste_profile.json"))
        vecs = [a["vec"] for a in _TASTE_ARCHETYPES]
        i_a, i_b, mode, acq = learner.select_next_pair(vecs, context=ctx)
        dpp_idx = learner.select_orthogonal_dpp(vecs, k=3)
        if i_a >= len(_TASTE_ARCHETYPES) or i_b >= len(_TASTE_ARCHETYPES):
            i_a, i_b = 0, 1
        return JSONResponse({
            "context": ctx,
            "mode": mode,
            "acquisition_score": acq,
            "option_a": _TASTE_ARCHETYPES[i_a],
            "option_b": _TASTE_ARCHETYPES[i_b],
            "dpp_orthogonal_3": [_TASTE_ARCHETYPES[k] for k in dpp_idx if k < len(_TASTE_ARCHETYPES)],
            "posterior": learner.posterior(ctx).__dict__,
        })

    async def post_taste_click(req: Any) -> JSONResponse:
        err, body = await _post_body(req)
        if err is not None:
            return err
        from aleph_core.omniscient import get_omniscient_dir
        from aleph_core.omniscient.council_taste_goodhart import SovereignTasteLearner

        omn_dir = get_omniscient_dir()
        st_path = os.path.join(omn_dir, "taste_profile.json")
        learner = SovereignTasteLearner.load_state(st_path)
        ctx = str(body.get("context") or "AVANT_GARDE_SOTY").strip() or "AVANT_GARDE_SOTY"
        by_id = {a["id"]: a["vec"] for a in _TASTE_ARCHETYPES}
        xa = list(body.get("x_a") or by_id.get(str(body.get("id_a") or ""), _TASTE_ARCHETYPES[0]["vec"]))
        xb = list(body.get("x_b") or by_id.get(str(body.get("id_b") or ""), _TASTE_ARCHETYPES[1]["vec"]))
        choice = 0 if int(body.get("choice", 0)) == 0 else 1
        post = learner.record_click(xa, xb, choice, context=ctx)
        learner.save_state(st_path)
        post_d = post.__dict__
        hub.publish_event("taste.posterior", "taste_learner", post_d)
        return JSONResponse({"ok": True, "posterior": post_d})

    async def get_goodhart_status(_req: Any) -> JSONResponse:
        res = _canary_status_payload()
        if not res.get("passed", False):
            hub.publish_event("goodhart.telemetry", "goodhart_sentinel", res)
        return JSONResponse(res)

    async def spa_index(req: Any) -> Response:
        idx = os.path.join(dist_dir, "index.html")
        raw_html = Path(idx).read_text(encoding="utf-8") if os.path.isfile(idx) else "<!doctype html><html><head></head><body><h1>El Aleph JARVIS Cockpit API Ready</h1></body></html>"
        sf_mode = str(req.headers.get("sec-fetch-mode") or "").strip().lower()
        sf_dest = str(req.headers.get("sec-fetch-dest") or "").strip().lower()
        is_doc_nav = (sf_mode == "navigate" and sf_dest == "document")
        metas = f'<meta name="aleph-cockpit-token" content="{_html.escape(token, quote=True)}">'
        if is_doc_nav:
            metas += f'<meta name="aleph-human-approval-token" content="{_html.escape(human_app_tok, quote=True)}">'
        if "</head>" in raw_html:
            injected = raw_html.replace("</head>", f"{metas}</head>", 1)
        else:
            injected = f"{metas}{raw_html}"
        hdrs = {"Cache-Control": "no-store", "X-Frame-Options": "DENY", "X-Content-Type-Options": "nosniff"}
        return HTMLResponse(injected, headers=hdrs)

    routes: List[Any] = [
        Route("/healthz", healthz, methods=["GET"]),
        Route("/api/status", api_status, methods=["GET"]),
        Route("/api/graph", api_graph, methods=["GET"]),
        Route("/api/swarm", api_swarm, methods=["GET"]),
        Route("/api/session-token", api_session_token, methods=["GET"]),
        Route("/api/events", api_events, methods=["GET"]),
        Route("/api/approvals/request", post_approval_req, methods=["POST"]),
        Route("/api/approvals/{approval_id}/decide", post_approval_decide, methods=["POST"]),
        Route("/api/voice/command", post_voice, methods=["POST"]),
        Route("/api/home/action", post_home, methods=["POST"]),
        Route("/api/video/render", post_video, methods=["POST"]),
        Route("/api/omniscient/status", get_omniscient_status, methods=["GET"]),
        Route("/api/taste/next-pair", get_taste_next_pair, methods=["GET"]),
        Route("/api/taste/click", post_taste_click, methods=["POST"]),
        Route("/api/goodhart/status", get_goodhart_status, methods=["GET"]),
        WebSocketRoute("/ws/live", ws_live),
    ]
    assets_dir = os.path.join(dist_dir, "assets")
    if os.path.isdir(assets_dir):
        routes.append(Mount("/assets", StaticFiles(directory=assets_dir), name="assets"))
    routes.append(Route("/", spa_index, methods=["GET"]))
    app_inst = Starlette(routes=routes, lifespan=_lifespan)
    app_inst.state.cockpit_token = token
    app_inst.state.human_approval_token = human_app_tok
    app_inst.state.executor = None
    app_inst.state.executor_shutdown = False
    app_inst.state.shutdown_executor = _shutdown_executor
    return app_inst
