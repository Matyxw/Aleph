"""Memoria bitemporal offline-first (Graphiti/Zep-style SQLite WAL) + sincronización multi-dispositivo Supabase/PostgREST."""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import logging
import os
import sqlite3
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

from aleph_core.config import get_runtime_dir
from aleph_core.evolution.meta_harness_h2 import GraduatedInstinctRegistry
from aleph_core.security.aegis_shield import AegisShield
from aleph_core.state.event_log import redact_secrets_obj

_LOG = logging.getLogger(__name__)


class CloudMemorySecurityError(PermissionError):
    """Error lanzado al intentar persistir o importar un hecho bloqueado por AegisShield."""


SUPABASE_ALEPH_MEMORY_SQL: str = """-- El Aleph v33 — Esquema Canónico de Memoria Bitemporal & Sincronización Multi-Dispositivo (PostgreSQL 18 / Supabase)
-- Verificado formalmente por SupabaseDeepRLSAndSecurityDefinerProver (Zero-Trust RLS)

CREATE TABLE IF NOT EXISTS public.aleph_temporal_facts (
    fact_id TEXT PRIMARY KEY,
    owner_id UUID NOT NULL,
    entity TEXT NOT NULL,
    relation TEXT NOT NULL,
    value_text TEXT NOT NULL,
    fact_sha256 TEXT NOT NULL,
    confidence DOUBLE PRECISION NOT NULL DEFAULT 0.85,
    valid_from TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    valid_until TIMESTAMPTZ NULL,
    ingested_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    superseded_by TEXT NULL,
    source_device TEXT NOT NULL DEFAULT 'local',
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb
);

CREATE INDEX IF NOT EXISTS idx_aleph_facts_owner_entity
    ON public.aleph_temporal_facts (owner_id, entity, relation, valid_until);

CREATE TABLE IF NOT EXISTS public.aleph_instincts (
    instinct_id TEXT PRIMARY KEY,
    owner_id UUID NOT NULL,
    pattern_sig TEXT NOT NULL,
    domain TEXT NOT NULL,
    rule_text TEXT NOT NULL,
    confidence DOUBLE PRECISION NOT NULL DEFAULT 0.35,
    confirmations INTEGER NOT NULL DEFAULT 1,
    failures INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'candidate',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_triggered_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (owner_id, pattern_sig)
);

CREATE INDEX IF NOT EXISTS idx_aleph_instincts_owner_status
    ON public.aleph_instincts (owner_id, status, confidence DESC);

CREATE TABLE IF NOT EXISTS public.aleph_beads (
    bead_id TEXT PRIMARY KEY,
    owner_id UUID NOT NULL,
    title TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'task',
    status TEXT NOT NULL DEFAULT 'open',
    priority INTEGER NOT NULL DEFAULT 2,
    depends_on JSONB NOT NULL DEFAULT '[]'::jsonb,
    spec_ref TEXT NULL,
    evidence_sha256 TEXT NULL,
    close_summary TEXT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_aleph_beads_owner_status
    ON public.aleph_beads (owner_id, status, priority ASC);

CREATE TABLE IF NOT EXISTS public.aleph_session_digests (
    session_id TEXT PRIMARY KEY,
    owner_id UUID NOT NULL,
    goal TEXT NOT NULL,
    head_sha256 TEXT NOT NULL,
    verified BOOLEAN NOT NULL DEFAULT FALSE,
    reward DOUBLE PRECISION NOT NULL DEFAULT 0.0,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Blindaje Zero-Trust RLS en TODAS las tablas (ENABLE + FORCE + SELECT/INSERT/UPDATE/DELETE)
ALTER TABLE public.aleph_temporal_facts ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.aleph_temporal_facts FORCE ROW LEVEL SECURITY;
CREATE POLICY aleph_facts_sel ON public.aleph_temporal_facts FOR SELECT USING (auth.uid() = owner_id);
CREATE POLICY aleph_facts_ins ON public.aleph_temporal_facts FOR INSERT WITH CHECK (auth.uid() = owner_id);
CREATE POLICY aleph_facts_upd ON public.aleph_temporal_facts FOR UPDATE USING (auth.uid() = owner_id) WITH CHECK (auth.uid() = owner_id);
CREATE POLICY aleph_facts_del ON public.aleph_temporal_facts FOR DELETE USING (auth.uid() = owner_id);

ALTER TABLE public.aleph_instincts ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.aleph_instincts FORCE ROW LEVEL SECURITY;
CREATE POLICY aleph_instincts_sel ON public.aleph_instincts FOR SELECT USING (auth.uid() = owner_id);
CREATE POLICY aleph_instincts_ins ON public.aleph_instincts FOR INSERT WITH CHECK (auth.uid() = owner_id);
CREATE POLICY aleph_instincts_upd ON public.aleph_instincts FOR UPDATE USING (auth.uid() = owner_id) WITH CHECK (auth.uid() = owner_id);
CREATE POLICY aleph_instincts_del ON public.aleph_instincts FOR DELETE USING (auth.uid() = owner_id);

ALTER TABLE public.aleph_beads ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.aleph_beads FORCE ROW LEVEL SECURITY;
CREATE POLICY aleph_beads_sel ON public.aleph_beads FOR SELECT USING (auth.uid() = owner_id);
CREATE POLICY aleph_beads_ins ON public.aleph_beads FOR INSERT WITH CHECK (auth.uid() = owner_id);
CREATE POLICY aleph_beads_upd ON public.aleph_beads FOR UPDATE USING (auth.uid() = owner_id) WITH CHECK (auth.uid() = owner_id);
CREATE POLICY aleph_beads_del ON public.aleph_beads FOR DELETE USING (auth.uid() = owner_id);

ALTER TABLE public.aleph_session_digests ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.aleph_session_digests FORCE ROW LEVEL SECURITY;
CREATE POLICY aleph_sessions_sel ON public.aleph_session_digests FOR SELECT USING (auth.uid() = owner_id);
CREATE POLICY aleph_sessions_ins ON public.aleph_session_digests FOR INSERT WITH CHECK (auth.uid() = owner_id);
CREATE POLICY aleph_sessions_upd ON public.aleph_session_digests FOR UPDATE USING (auth.uid() = owner_id) WITH CHECK (auth.uid() = owner_id);
CREATE POLICY aleph_sessions_del ON public.aleph_session_digests FOR DELETE USING (auth.uid() = owner_id);
"""


def _to_iso_utc(dt_or_str: Optional[Union[_dt.datetime, str]] = None) -> str:
    """Normaliza cualquier datetime o ISO-8601 a UTC fijo `YYYY-MM-DDTHH:MM:SS.ffffffZ`."""
    if dt_or_str is None:
        dt = _dt.datetime.now(_dt.timezone.utc)
    elif isinstance(dt_or_str, _dt.datetime):
        dt = dt_or_str if dt_or_str.tzinfo is not None else dt_or_str.replace(tzinfo=_dt.timezone.utc)
        dt = dt.astimezone(_dt.timezone.utc)
    else:
        raw = str(dt_or_str).strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        dt = _dt.datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=_dt.timezone.utc)
        else:
            dt = dt.astimezone(_dt.timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _row_to_fact_dict(row: sqlite3.Row) -> Dict[str, Any]:
    d = dict(row)
    raw_meta = str(d.get("metadata_json") or "{}")
    try:
        meta = json.loads(raw_meta)
    except json.JSONDecodeError:
        meta = {}
    return {
        "fact_id": str(d.get("fact_id", "")),
        "entity": str(d.get("entity", "")),
        "relation": str(d.get("relation", "")),
        "value_text": str(d.get("value_text", "")),
        "fact_sha256": str(d.get("fact_sha256", "")),
        "confidence": float(d.get("confidence", 0.85)),
        "valid_from": str(d.get("valid_from", "")),
        "valid_until": str(d.get("valid_until")) if d.get("valid_until") is not None else None,
        "ingested_at": str(d.get("ingested_at", "")),
        "superseded_by": str(d.get("superseded_by")) if d.get("superseded_by") is not None else None,
        "source_device": str(d.get("source_device", "local")),
        "metadata": meta if isinstance(meta, dict) else {},
    }


class BitemporalMemoryGraph:
    """Grafo bitemporal offline-first en SQLite WAL con invalidación no destructiva y viaje en el tiempo."""

    def __init__(
        self,
        db_path: Optional[str] = None,
        repo_root: Optional[str] = None,
    ) -> None:
        resolved = db_path if db_path else os.path.join(get_runtime_dir(repo_root), "cloud_memory_cache.db")
        self.db_path = str(os.path.abspath(resolved))
        parent_dir = os.path.dirname(self.db_path)
        if parent_dir:
            os.makedirs(parent_dir, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=5.0)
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
                CREATE TABLE IF NOT EXISTS temporal_facts (
                    fact_id TEXT PRIMARY KEY,
                    entity TEXT NOT NULL,
                    relation TEXT NOT NULL,
                    value_text TEXT NOT NULL,
                    fact_sha256 TEXT NOT NULL,
                    confidence REAL NOT NULL DEFAULT 0.85,
                    valid_from TEXT NOT NULL,
                    valid_until TEXT NULL,
                    ingested_at TEXT NOT NULL,
                    superseded_by TEXT NULL,
                    source_device TEXT NOT NULL DEFAULT 'local',
                    metadata_json TEXT NOT NULL DEFAULT '{}'
                );
                CREATE INDEX IF NOT EXISTS idx_tf_entity_rel ON temporal_facts(entity, relation, valid_until);
                CREATE INDEX IF NOT EXISTS idx_tf_valid_range ON temporal_facts(valid_from, valid_until);
                """
            )
            conn.commit()
        finally:
            conn.close()

    def _validate_and_sanitize(
        self,
        entity: str,
        relation: str,
        value_text: str,
        source_device: str,
        metadata: Optional[Dict[str, Any]],
    ) -> Tuple[str, str, str, str, Dict[str, Any]]:
        ent = str(entity or "").strip()
        rel = str(relation or "").strip()
        val = str(value_text or "").strip()
        if not ent or not rel or not val:
            raise ValueError("entity, relation and value_text must be non-empty")

        safe_obj = redact_secrets_obj({
            "entity": ent,
            "relation": rel,
            "value_text": val,
            "source_device": str(source_device or "local").strip() or "local",
            "metadata": dict(metadata) if isinstance(metadata, dict) else {},
        })
        s_ent = str(safe_obj.get("entity", ent))
        s_rel = str(safe_obj.get("relation", rel))
        s_val = str(safe_obj.get("value_text", val))
        s_dev = str(safe_obj.get("source_device", "local"))
        s_meta = dict(safe_obj.get("metadata", {}))

        combined_scan = f"{s_ent}\n{s_rel}\n{s_val}\n{json.dumps(s_meta, ensure_ascii=False, default=str)}"
        scan = AegisShield.scan_text(combined_scan)
        if not scan.safe:
            rules = ",".join(f.rule_id for f in scan.findings[:3])
            raise CloudMemorySecurityError(f"AegisShield blocked bitemporal fact: {rules}")

        return s_ent, s_rel, s_val, s_dev, s_meta

    def assert_fact(
        self,
        entity: str,
        relation: str,
        value_text: str,
        confidence: float = 0.85,
        valid_from: Optional[Union[_dt.datetime, str]] = None,
        source_device: str = "local",
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Inserta o supera hechos bitemporales atómicamente sin eliminar historial."""
        ent, rel, val, dev, safe_meta = self._validate_and_sanitize(entity, relation, value_text, source_device, metadata)
        conf = round(max(0.0, min(1.0, float(confidence))), 4)
        vf_iso = _to_iso_utc(valid_from)
        ing_iso = _to_iso_utc(None)

        canonical_payload = json.dumps(
            {"entity": ent, "relation": rel, "value_text": val, "valid_from": vf_iso},
            sort_keys=True,
            separators=(",", ":"),
        )
        fact_sha = hashlib.sha256(canonical_payload.encode("utf-8")).hexdigest()
        fact_id = f"fact-{fact_sha[:16]}"
        meta_json = json.dumps(safe_meta, ensure_ascii=False, sort_keys=True)

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            active_rows = conn.execute(
                "SELECT * FROM temporal_facts WHERE entity = ? AND relation = ? AND valid_until IS NULL",
                (ent, rel),
            ).fetchall()

            for row in active_rows:
                rd = dict(row)
                if str(rd.get("value_text", "")) == val:
                    existing_id = str(rd.get("fact_id", ""))
                    merged_conf = round(max(float(rd.get("confidence", 0.85)), conf), 4)
                    conn.execute(
                        "UPDATE temporal_facts SET confidence = ?, ingested_at = ? WHERE fact_id = ?",
                        (merged_conf, ing_iso, existing_id),
                    )
                    conn.commit()
                    updated = conn.execute("SELECT * FROM temporal_facts WHERE fact_id = ?", (existing_id,)).fetchone()
                    out = _row_to_fact_dict(updated) if updated is not None else {}
                    out["idempotent_update"] = True
                    out["superseded_fact_ids"] = []
                    return out

            superseded_ids: List[str] = []
            for row in active_rows:
                old_id = str(dict(row).get("fact_id", ""))
                superseded_ids.append(old_id)
                conn.execute(
                    "UPDATE temporal_facts SET valid_until = ?, superseded_by = ? WHERE fact_id = ?",
                    (vf_iso, fact_id, old_id),
                )

            conn.execute(
                """
                INSERT OR REPLACE INTO temporal_facts (
                    fact_id, entity, relation, value_text, fact_sha256,
                    confidence, valid_from, valid_until, ingested_at,
                    superseded_by, source_device, metadata_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?, NULL, ?, ?)
                """,
                (fact_id, ent, rel, val, fact_sha, conf, vf_iso, ing_iso, dev, meta_json),
            )
            conn.commit()
            saved = conn.execute("SELECT * FROM temporal_facts WHERE fact_id = ?", (fact_id,)).fetchone()
            result = _row_to_fact_dict(saved) if saved is not None else {}
            result["idempotent_update"] = False
            result["superseded_fact_ids"] = superseded_ids
            return result
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def query_facts(
        self,
        entity: Optional[str] = None,
        relation: Optional[str] = None,
        as_of: Optional[Union[_dt.datetime, str]] = None,
        include_expired: bool = False,
        limit: int = 20,
    ) -> List[Dict[str, Any]]:
        """Consulta hechos parametrizados soportando viaje en el tiempo exacto `as_of`."""
        clauses: List[str] = []
        params: List[Any] = []
        if entity is not None and str(entity).strip():
            clauses.append("entity = ?")
            params.append(str(entity).strip())
        if relation is not None and str(relation).strip():
            clauses.append("relation = ?")
            params.append(str(relation).strip())
        if as_of is not None:
            as_of_iso = _to_iso_utc(as_of)
            clauses.append("valid_from <= ? AND (valid_until IS NULL OR valid_until > ?)")
            params.extend([as_of_iso, as_of_iso])
        elif not include_expired:
            clauses.append("valid_until IS NULL")

        where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        lim = max(1, min(int(limit), 200))
        sql = (
            f"SELECT * FROM temporal_facts {where_sql} "
            "ORDER BY valid_from DESC, ingested_at DESC LIMIT ?"
        )
        params.append(lim)
        conn = self._connect()
        try:
            rows = conn.execute(sql, tuple(params)).fetchall()
            return [_row_to_fact_dict(r) for r in rows]
        finally:
            conn.close()

    def invalidate_fact(
        self,
        fact_id: str,
        valid_until: Optional[Union[_dt.datetime, str]] = None,
        reason: str = "",
    ) -> Dict[str, Any]:
        """Marca un hecho con `valid_until` sin destruirlo físicamente."""
        until_iso = _to_iso_utc(valid_until)
        safe_reason = str(redact_secrets_obj(str(reason or "")))
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM temporal_facts WHERE fact_id = ?", (fact_id,)).fetchone()
            if row is None:
                raise KeyError(f"Fact not found: {fact_id}")
            try:
                meta = json.loads(str(row["metadata_json"] or "{}"))
            except json.JSONDecodeError:
                meta = {}
            if not isinstance(meta, dict):
                meta = {}
            if safe_reason:
                meta["invalidation_reason"] = safe_reason
            conn.execute(
                "UPDATE temporal_facts SET valid_until = ?, metadata_json = ? WHERE fact_id = ?",
                (until_iso, json.dumps(meta, ensure_ascii=False, sort_keys=True), fact_id),
            )
            conn.commit()
            updated = conn.execute("SELECT * FROM temporal_facts WHERE fact_id = ?", (fact_id,)).fetchone()
            return _row_to_fact_dict(updated) if updated is not None else {}
        finally:
            conn.close()

    def timeline_for_entity(
        self,
        entity: str,
        relation: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Devuelve la línea temporal completa (vigentes + superados) en orden cronológico."""
        clauses = ["entity = ?"]
        params: List[Any] = [str(entity).strip()]
        if relation is not None and str(relation).strip():
            clauses.append("relation = ?")
            params.append(str(relation).strip())
        sql = (
            f"SELECT * FROM temporal_facts WHERE {' AND '.join(clauses)} "
            "ORDER BY valid_from ASC, ingested_at ASC"
        )
        conn = self._connect()
        try:
            rows = conn.execute(sql, tuple(params)).fetchall()
            return [_row_to_fact_dict(r) for r in rows]
        finally:
            conn.close()

    def upsert_remote_fact(self, record: Dict[str, Any]) -> Dict[str, Any]:
        """Importa un hecho remoto tras validarlo con AegisShield y redact_secrets_obj."""
        fid = str(record.get("fact_id") or "").strip()
        if not fid:
            raise ValueError("Remote fact missing fact_id")
        ent, rel, val, dev, safe_meta = self._validate_and_sanitize(
            str(record.get("entity") or ""),
            str(record.get("relation") or ""),
            str(record.get("value_text") or ""),
            str(record.get("source_device") or "remote"),
            record.get("metadata") if isinstance(record.get("metadata"), dict) else {},
        )
        conf = round(max(0.0, min(1.0, float(record.get("confidence", 0.85)))), 4)
        vf_iso = _to_iso_utc(record.get("valid_from"))
        vu_raw = record.get("valid_until")
        vu_iso = _to_iso_utc(vu_raw) if vu_raw is not None and str(vu_raw).strip() else None
        ing_iso = _to_iso_utc(record.get("ingested_at"))
        sup_by = str(record.get("superseded_by")) if record.get("superseded_by") else None
        fact_sha = str(record.get("fact_sha256") or "") or hashlib.sha256(
            f"{ent}|{rel}|{val}|{vf_iso}".encode("utf-8")
        ).hexdigest()

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            cur = conn.execute("SELECT * FROM temporal_facts WHERE fact_id = ?", (fid,)).fetchone()
            if cur is not None:
                cur_d = dict(cur)
                local_vu = str(cur_d.get("valid_until")) if cur_d.get("valid_until") is not None else None
                merged_vu = local_vu or vu_iso
                if local_vu is not None and vu_iso is not None:
                    merged_vu = min(local_vu, vu_iso)
                merged_sup = str(cur_d.get("superseded_by")) if cur_d.get("superseded_by") is not None else sup_by
                merged_conf = round(max(float(cur_d.get("confidence", 0.85)), conf), 4)
                conn.execute(
                    "UPDATE temporal_facts SET confidence = ?, valid_until = ?, superseded_by = ? WHERE fact_id = ?",
                    (merged_conf, merged_vu, merged_sup, fid),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO temporal_facts (
                        fact_id, entity, relation, value_text, fact_sha256,
                        confidence, valid_from, valid_until, ingested_at,
                        superseded_by, source_device, metadata_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        fid,
                        ent,
                        rel,
                        val,
                        fact_sha,
                        conf,
                        vf_iso,
                        vu_iso,
                        ing_iso,
                        sup_by,
                        dev,
                        json.dumps(safe_meta, ensure_ascii=False, sort_keys=True),
                    ),
                )
            conn.commit()
            saved = conn.execute("SELECT * FROM temporal_facts WHERE fact_id = ?", (fid,)).fetchone()
            return _row_to_fact_dict(saved) if saved is not None else {}
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def get_stats(self) -> Dict[str, Any]:
        conn = self._connect()
        try:
            total = int(conn.execute("SELECT COUNT(*) FROM temporal_facts").fetchone()[0])
            active = int(conn.execute("SELECT COUNT(*) FROM temporal_facts WHERE valid_until IS NULL").fetchone()[0])
            return {
                "total_facts": total,
                "active_facts": active,
                "superseded_facts": max(0, total - active),
                "db_path": self.db_path,
            }
        finally:
            conn.close()


def _default_http_transport(
    method: str,
    url: str,
    headers: Dict[str, str],
    body: Optional[bytes],
    timeout_sec: float,
) -> Tuple[int, bytes]:
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=max(0.5, float(timeout_sec))) as resp:
            return int(getattr(resp, "status", 200)), resp.read()
    except urllib.error.HTTPError as exc:
        err_bytes = exc.read() if hasattr(exc, "read") else b""
        return int(exc.code), err_bytes


class SupabaseCloudSyncClient:
    """Cliente ligero PostgREST multi-dispositivo con CRDT lattice merge, redacción y barrera Aegis."""

    def __init__(
        self,
        supabase_url: Optional[str] = None,
        api_key: Optional[str] = None,
        owner_id: Optional[str] = None,
        device_id: Optional[str] = None,
        timeout_sec: float = 10.0,
        http_transport: Optional[
            Callable[[str, str, Dict[str, str], Optional[bytes], float], Tuple[int, bytes]]
        ] = None,
    ) -> None:
        raw_url = (
            supabase_url
            if supabase_url is not None
            else (os.environ.get("ALEPH_SUPABASE_URL") or os.environ.get("SUPABASE_URL") or "")
        )
        raw_key = (
            api_key
            if api_key is not None
            else (
                os.environ.get("ALEPH_SUPABASE_KEY")
                or os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
                or os.environ.get("SUPABASE_ANON_KEY")
                or ""
            )
        )
        raw_owner = (
            owner_id
            if owner_id is not None
            else (os.environ.get("ALEPH_SUPABASE_OWNER_ID") or "00000000-0000-0000-0000-000000000000")
        )
        self.supabase_url = str(raw_url).strip().rstrip("/")
        self.api_key = str(raw_key).strip()
        self.owner_id = str(raw_owner).strip() or "00000000-0000-0000-0000-000000000000"
        self.device_id = str(device_id or os.environ.get("COMPUTERNAME") or "local").strip() or "local"
        self.timeout_sec = max(1.0, float(timeout_sec))
        self._transport = http_transport if http_transport is not None else _default_http_transport

    def is_configured(self) -> bool:
        """Valida credenciales presentes y URL segura (HTTPS o localhost; bloquea 169.254.169.254)."""
        if not self.supabase_url or not self.api_key:
            return False
        parsed = urllib.parse.urlsplit(self.supabase_url)
        host = (parsed.hostname or "").lower()
        if host == "169.254.169.254" or not host:
            return False
        if parsed.scheme == "https":
            return True
        return parsed.scheme == "http" and host in ("127.0.0.1", "localhost")

    def _headers(self, prefer: Optional[str] = None) -> Dict[str, str]:
        hdrs = {
            "apikey": self.api_key,
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        if prefer:
            hdrs["Prefer"] = prefer
        return hdrs

    def sync_instincts(self, registry: GraduatedInstinctRegistry) -> Dict[str, Any]:
        """Sincroniza `instincts.db` contra `aleph_instincts` con lattice CRDT y defensa Aegis."""
        if not self.is_configured():
            return {
                "synced": False,
                "mode": "offline_local_only",
                "pushed": 0,
                "pulled": 0,
                "merged": 0,
                "rejected_remote": 0,
            }

        local_items = registry.list_instincts()
        outbound_rows: List[Dict[str, Any]] = []
        for item in local_items:
            if str(item.get("status", "")) == "rejected":
                continue
            rtxt = str(item.get("rule_text", ""))
            if not AegisShield.scan_text(rtxt).safe:
                continue
            clean = redact_secrets_obj({
                "instinct_id": item.get("instinct_id"),
                "owner_id": self.owner_id,
                "pattern_sig": item.get("pattern_sig"),
                "domain": item.get("domain"),
                "rule_text": rtxt,
                "confidence": float(item.get("confidence", 0.35)),
                "confirmations": int(item.get("confirmations", 1)),
                "failures": int(item.get("failures", 0)),
                "status": str(item.get("status", "candidate")),
                "created_at": item.get("created_at"),
                "updated_at": item.get("updated_at"),
                "last_triggered_at": item.get("last_triggered_at"),
            })
            outbound_rows.append(clean)

        pushed = 0
        if outbound_rows:
            push_url = f"{self.supabase_url}/rest/v1/aleph_instincts?on_conflict=owner_id,pattern_sig"
            body = json.dumps(outbound_rows, ensure_ascii=False).encode("utf-8")
            sc, resp_bytes = self._transport(
                "POST",
                push_url,
                self._headers(prefer="resolution=merge-duplicates,return=representation"),
                body,
                self.timeout_sec,
            )
            if 200 <= sc < 300:
                pushed = len(outbound_rows)
            else:
                _LOG.warning("Supabase sync_instincts push HTTP %s: %s", sc, resp_bytes[:200])

        pull_url = f"{self.supabase_url}/rest/v1/aleph_instincts?owner_id=eq.{urllib.parse.quote(self.owner_id)}&select=*"
        sc_get, get_bytes = self._transport("GET", pull_url, self._headers(), None, self.timeout_sec)
        pulled = 0
        merged = 0
        rejected_remote = 0
        if 200 <= sc_get < 300:
            try:
                remote_rows = json.loads(get_bytes.decode("utf-8", errors="replace") or "[]")
            except json.JSONDecodeError:
                remote_rows = []
            if not isinstance(remote_rows, list):
                remote_rows = []

            conn = registry._connect()
            try:
                for row in remote_rows:
                    if not isinstance(row, dict):
                        continue
                    rtxt_raw = str(row.get("rule_text", ""))
                    psig = str(row.get("pattern_sig", "")).strip()
                    if not psig or not rtxt_raw:
                        rejected_remote += 1
                        continue
                    if not AegisShield.scan_text(f"{psig} {rtxt_raw}").safe:
                        rejected_remote += 1
                        continue

                    pulled += 1
                    safe_r = redact_secrets_obj(row)
                    rtxt = str(safe_r.get("rule_text", rtxt_raw))
                    r_conf = float(safe_r.get("confidence", 0.35))
                    r_confirms = int(safe_r.get("confirmations", 1))
                    r_fails = int(safe_r.get("failures", 0))
                    r_status = str(safe_r.get("status", "candidate"))
                    r_domain = str(safe_r.get("domain", "general"))
                    now_iso = _to_iso_utc(None)
                    r_last = str(safe_r.get("last_triggered_at") or now_iso)
                    r_created = str(safe_r.get("created_at") or now_iso)
                    r_updated = str(safe_r.get("updated_at") or now_iso)

                    existing = conn.execute("SELECT * FROM instincts WHERE pattern_sig = ?", (psig,)).fetchone()
                    if existing is None:
                        inst_id = str(safe_r.get("instinct_id") or ("inst-" + hashlib.sha256(psig.encode("utf-8")).hexdigest()[:10]))
                        init_status = "promoted" if (r_status == "promoted" or r_conf >= 0.80) else (
                            "decayed" if (r_status == "decayed" or r_conf < 0.15) else "candidate"
                        )
                        conn.execute(
                            """
                            INSERT INTO instincts (
                                instinct_id, pattern_sig, domain, rule_text, confidence,
                                confirmations, failures, status, created_at, updated_at, last_triggered_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (inst_id, psig, r_domain, rtxt, r_conf, r_confirms, r_fails, init_status, r_created, r_updated, r_last),
                        )
                        merged += 1
                    else:
                        ex_d = dict(existing)
                        m_conf = round(max(float(ex_d.get("confidence", 0.35)), r_conf), 4)
                        m_confirms = max(int(ex_d.get("confirmations", 1)), r_confirms)
                        m_fails = max(int(ex_d.get("failures", 0)), r_fails)
                        loc_status = str(ex_d.get("status", "candidate"))
                        if loc_status == "promoted" or r_status == "promoted" or m_conf >= 0.80:
                            m_status = "promoted"
                        elif (loc_status == "decayed" and r_status == "decayed") or m_conf < 0.15:
                            m_status = "decayed"
                        else:
                            m_status = "candidate"
                        m_last = max(str(ex_d.get("last_triggered_at", "")), r_last)
                        conn.execute(
                            """
                            UPDATE instincts
                            SET confidence = ?, confirmations = ?, failures = ?, status = ?,
                                updated_at = ?, last_triggered_at = ?
                            WHERE pattern_sig = ?
                            """,
                            (m_conf, m_confirms, m_fails, m_status, now_iso, m_last, psig),
                        )
                        merged += 1
                conn.commit()
            finally:
                conn.close()

        return {
            "synced": True,
            "mode": "supabase_postgrest",
            "pushed": pushed,
            "pulled": pulled,
            "merged": merged,
            "rejected_remote": rejected_remote,
        }

    def sync_temporal_facts(self, graph: BitemporalMemoryGraph) -> Dict[str, Any]:
        """Sincroniza hechos bitemporales contra `aleph_temporal_facts` protegiendo secretos."""
        if not self.is_configured():
            return {
                "synced": False,
                "mode": "offline_local_only",
                "pushed": 0,
                "pulled": 0,
                "imported": 0,
                "rejected_remote": 0,
            }

        conn = graph._connect()
        try:
            all_rows = [_row_to_fact_dict(r) for r in conn.execute("SELECT * FROM temporal_facts").fetchall()]
        finally:
            conn.close()

        outbound_rows: List[Dict[str, Any]] = []
        for item in all_rows:
            payload = redact_secrets_obj({
                "fact_id": item.get("fact_id"),
                "owner_id": self.owner_id,
                "entity": item.get("entity"),
                "relation": item.get("relation"),
                "value_text": item.get("value_text"),
                "fact_sha256": item.get("fact_sha256"),
                "confidence": item.get("confidence", 0.85),
                "valid_from": item.get("valid_from"),
                "valid_until": item.get("valid_until"),
                "ingested_at": item.get("ingested_at"),
                "superseded_by": item.get("superseded_by"),
                "source_device": item.get("source_device", self.device_id),
                "metadata": item.get("metadata", {}),
            })
            outbound_rows.append(payload)

        pushed = 0
        if outbound_rows:
            push_url = f"{self.supabase_url}/rest/v1/aleph_temporal_facts?on_conflict=fact_id"
            body = json.dumps(outbound_rows, ensure_ascii=False).encode("utf-8")
            sc, _rb = self._transport(
                "POST",
                push_url,
                self._headers(prefer="resolution=merge-duplicates,return=representation"),
                body,
                self.timeout_sec,
            )
            if 200 <= sc < 300:
                pushed = len(outbound_rows)

        pull_url = (
            f"{self.supabase_url}/rest/v1/aleph_temporal_facts"
            f"?owner_id=eq.{urllib.parse.quote(self.owner_id)}&select=*"
        )
        sc_get, get_bytes = self._transport("GET", pull_url, self._headers(), None, self.timeout_sec)
        pulled = 0
        imported = 0
        rejected_remote = 0
        if 200 <= sc_get < 300:
            try:
                remote_rows = json.loads(get_bytes.decode("utf-8", errors="replace") or "[]")
            except json.JSONDecodeError:
                remote_rows = []
            if isinstance(remote_rows, list):
                for row in remote_rows:
                    if not isinstance(row, dict):
                        continue
                    pulled += 1
                    try:
                        graph.upsert_remote_fact(row)
                        imported += 1
                    except Exception as exc:
                        _LOG.warning("Rejected remote temporal fact: %s", exc)
                        rejected_remote += 1

        return {
            "synced": True,
            "mode": "supabase_postgrest",
            "pushed": pushed,
            "pulled": pulled,
            "imported": imported,
            "rejected_remote": rejected_remote,
        }
