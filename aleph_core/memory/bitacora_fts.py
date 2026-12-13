"""Índice SQLite WAL + FTS5 BM25 sobre las 350+ reglas de `.aleph/BITACORA_MASTER_VAULT_V33.json`."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from aleph_core.config import get_runtime_dir

_LOG = logging.getLogger(__name__)
_FTS_SCHEMA_OK: set = set()
_FTS_IDX_MEMO: Dict[Tuple[str, str, str, str], Tuple[int, str]] = {}

_TOKEN_RE = re.compile(r"[0-9A-Za-zÀ-ÿ_]{2,}")
_STOPWORDS = frozenset({
    "de", "la", "el", "en", "lo", "los", "las", "un", "una", "al", "del",
    "y", "o", "u", "para", "con", "por", "sin", "sobre", "que", "como", "es",
    "si", "no", "su", "sus", "se", "the", "and", "or", "not", "near", "for",
    "with", "from", "that", "this", "into", "when", "where", "your", "are",
})


def _sanitize_fts_query(raw_query: str) -> Tuple[str, List[str]]:
    """Convierte texto arbitrario (incluso payloads hostiles) en consulta FTS5 segura."""
    seen: List[str] = []
    seen_set = set()
    for raw_tok in _TOKEN_RE.findall(str(raw_query or "").lower()):
        tok = raw_tok.strip("_")
        if len(tok) < 2 or tok in _STOPWORDS or tok in seen_set:
            continue
        seen_set.add(tok)
        seen.append(tok)
        if len(seen) >= 12:
            break
    if not seen:
        return "", []
    return " OR ".join(f'"{t}"*' for t in seen), seen


def _detect_tokenizer(conn: sqlite3.Connection) -> str:
    try:
        conn.execute('CREATE TEMP VIRTUAL TABLE _fts_probe USING fts5(x, tokenize="porter unicode61 remove_diacritics 2")')
        conn.execute("DROP TABLE _fts_probe")
        return "porter unicode61 remove_diacritics 2"
    except sqlite3.Error:
        return "porter unicode61"


def _normalize_vault_rules(raw_data: Any) -> List[Tuple[str, str, str, str, str, str]]:
    """Normaliza las 350+ reglas de BITACORA_MASTER_VAULT_V33.json sin perder ninguna."""
    items = raw_data.get("rules", []) if isinstance(raw_data, dict) else (raw_data if isinstance(raw_data, list) else [])
    rows: List[Tuple[str, str, str, str, str, str]] = []
    used_ids = set()
    for idx, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            continue
        canon_id = str(item.get("canon_id") or "").strip()
        reg_id = str(item.get("reg_id") or item.get("rule_id") or item.get("id") or f"REG-{idx:03d}").strip()
        uid = canon_id or reg_id
        if uid in used_ids:
            uid = f"{uid}_{idx}"
        used_ids.add(uid)

        shard = str(item.get("shard") or "").strip()
        categoria = str(item.get("categoria") or item.get("category") or "general").strip()
        domain = f"{shard}:{categoria}" if shard else categoria
        severity = str(item.get("prioridad") or item.get("priority") or item.get("severity") or "HIGH").strip()

        raw_tags = item.get("kg_entities") or item.get("tags") or []
        if isinstance(raw_tags, list):
            tags = ", ".join(str(t).strip() for t in raw_tags if str(t).strip())
        else:
            tags = str(raw_tags)

        si_c = str(item.get("si_clause") or "").strip()
        ent_c = str(item.get("entonces_clause") or "").strip()
        ev_c = str(item.get("evitar_clause") or "").strip()
        regla_op = str(item.get("regla_op") or item.get("directive") or "").strip()
        friccion = str(item.get("friccion") or "").strip()

        title_base = ent_c or regla_op or (f"{si_c} -> {ent_c}".strip(" ->")) or friccion or reg_id
        title = " ".join(title_base.split())[:220]

        parts = [reg_id, canon_id, categoria, shard, friccion, regla_op, si_c, ent_c, ev_c, tags]
        rule_text = " ".join(" ".join(p.split()) for p in parts if p)
        rows.append((uid, title, domain, severity, tags, rule_text))
    return rows


class BitacoraFTSIndex:
    """Índice SQLite WAL + FTS5 BM25 persistente en runtime cache con reconstrucción incremental por SHA-256."""

    def __init__(self, db_path: Optional[str] = None, repo_root: Optional[str] = None):
        if db_path:
            self.db_path = os.path.abspath(str(db_path))
        else:
            self.db_path = os.path.join(get_runtime_dir(repo_root), "bitacora_fts.db")
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        self._lock = threading.RLock()
        self._last_ok: Optional[Tuple[str, str, str, int, int, str]] = None
        self._init_schema()

    def _connect(self, readonly: bool = False) -> sqlite3.Connection:
        if readonly and os.path.isfile(self.db_path):
            uri = Path(self.db_path).resolve().as_uri() + "?mode=ro"
            conn = sqlite3.connect(uri, uri=True, timeout=2.0)
            conn.execute("PRAGMA temp_store = MEMORY;")
            return conn
        conn = sqlite3.connect(self.db_path, timeout=5.0)
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA synchronous = NORMAL;")
        conn.execute("PRAGMA busy_timeout = 5000;")
        conn.execute("PRAGMA temp_store = MEMORY;")
        return conn

    def _init_schema(self) -> None:
        if self.db_path in _FTS_SCHEMA_OK and os.path.isfile(self.db_path) and os.path.getsize(self.db_path) >= 4096:
            return
        with self._lock:
            if self.db_path in _FTS_SCHEMA_OK and os.path.isfile(self.db_path) and os.path.getsize(self.db_path) >= 4096:
                return
            conn = self._connect(readonly=True)
            try:
                tok = _detect_tokenizer(conn)
                conn.executescript(
                    f"""
                    CREATE TABLE IF NOT EXISTS vault_meta (
                        key TEXT PRIMARY KEY,
                        value TEXT NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS rules_store (
                        rule_id TEXT PRIMARY KEY,
                        title TEXT NOT NULL,
                        domain TEXT NOT NULL,
                        severity TEXT NOT NULL,
                        tags TEXT NOT NULL,
                        rule_text TEXT NOT NULL
                    );
                    CREATE VIRTUAL TABLE IF NOT EXISTS rules_fts USING fts5(
                        rule_id UNINDEXED,
                        title,
                        domain,
                        tags,
                        rule_text,
                        tokenize = '{tok}'
                    );
                    """
                )
                conn.commit()
                if len(_FTS_SCHEMA_OK) >= 64:
                    _FTS_SCHEMA_OK.clear()
                _FTS_SCHEMA_OK.add(self.db_path)
            finally:
                conn.close()

    def ensure_indexed(self, vault_json_path: str) -> Dict[str, Any]:
        """Fast-path < 1.5 ms por stat; reconstruye atómicamente solo si cambia el SHA-256 del vault."""
        t0 = time.perf_counter_ns()
        vpath = os.path.abspath(str(vault_json_path))
        st = os.stat(vpath)
        size_str, mtime_str = str(st.st_size), str(st.st_mtime_ns)

        with self._lock:
            mk = (self.db_path, vpath, size_str, mtime_str)
            mhit = _FTS_IDX_MEMO.get(mk)
            if mhit is not None and os.path.isfile(self.db_path) and os.path.getsize(self.db_path) >= 4096:
                return {"rebuilt": False, "rule_count": mhit[0], "vault_sha256": mhit[1], "duration_ms": round((time.perf_counter_ns() - t0) / 1_000_000.0, 3)}
            if self._last_ok is not None and self._last_ok[:3] == (vpath, size_str, mtime_str) and os.path.isfile(self.db_path):
                return {"rebuilt": False, "rule_count": self._last_ok[3], "vault_sha256": self._last_ok[5], "duration_ms": round((time.perf_counter_ns() - t0) / 1_000_000.0, 3)}
            ro_conn = self._connect(readonly=True)
            try:
                meta = dict(ro_conn.execute("SELECT key, value FROM vault_meta").fetchall())
                existing_count = int(meta.get("rule_count") or 0)
                if (
                    existing_count > 0
                    and meta.get("vault_path") == vpath
                    and meta.get("vault_size") == size_str
                    and meta.get("vault_mtime_ns") == mtime_str
                ):
                    vsha = meta.get("vault_sha256", "")
                    self._last_ok = (vpath, size_str, mtime_str, existing_count, st.st_size, vsha)
                    if len(_FTS_IDX_MEMO) >= 64:
                        _FTS_IDX_MEMO.clear()
                    _FTS_IDX_MEMO[mk] = (existing_count, vsha)
                    return {
                        "rebuilt": False,
                        "rule_count": existing_count,
                        "vault_sha256": vsha,
                        "duration_ms": round((time.perf_counter_ns() - t0) / 1_000_000.0, 3),
                    }
            finally:
                ro_conn.close()

            with open(vpath, "rb") as vault_fh:
                raw_bytes = vault_fh.read()
            sha = hashlib.sha256(raw_bytes).hexdigest()

            conn = self._connect(readonly=False)
            try:
                meta = dict(conn.execute("SELECT key, value FROM vault_meta").fetchall())
                existing_count = int(meta.get("rule_count") or 0)
                if existing_count > 0 and meta.get("vault_sha256") == sha and meta.get("vault_path") == vpath:
                    conn.execute("BEGIN IMMEDIATE")
                    conn.execute("INSERT OR REPLACE INTO vault_meta(key, value) VALUES ('vault_mtime_ns', ?)", (mtime_str,))
                    conn.execute("INSERT OR REPLACE INTO vault_meta(key, value) VALUES ('vault_size', ?)", (size_str,))
                    conn.commit()
                    return {
                        "rebuilt": False,
                        "rule_count": existing_count,
                        "vault_sha256": sha,
                        "duration_ms": round((time.perf_counter_ns() - t0) / 1_000_000.0, 3),
                    }

                rows = _normalize_vault_rules(json.loads(raw_bytes.decode("utf-8")))
                conn.execute("BEGIN IMMEDIATE")
                try:
                    conn.execute("DELETE FROM rules_fts")
                    conn.execute("DELETE FROM rules_store")
                    conn.executemany(
                        "INSERT INTO rules_store(rule_id, title, domain, severity, tags, rule_text) VALUES (?, ?, ?, ?, ?, ?)",
                        rows,
                    )
                    conn.executemany(
                        "INSERT INTO rules_fts(rule_id, title, domain, tags, rule_text) VALUES (?, ?, ?, ?, ?)",
                        [(uid, title, dom, tags, txt) for uid, title, dom, _sev, tags, txt in rows],
                    )
                    meta_items = [
                        ("vault_path", vpath),
                        ("vault_size", size_str),
                        ("vault_mtime_ns", mtime_str),
                        ("vault_sha256", sha),
                        ("rule_count", str(len(rows))),
                    ]
                    conn.executemany("INSERT OR REPLACE INTO vault_meta(key, value) VALUES (?, ?)", meta_items)
                    conn.commit()
                except Exception:
                    conn.rollback()
                    raise

                self._last_ok = (vpath, size_str, mtime_str, len(rows), st.st_size, sha)
                if len(_FTS_IDX_MEMO) >= 64:
                    _FTS_IDX_MEMO.clear()
                _FTS_IDX_MEMO[mk] = (len(rows), sha)
                return {
                    "rebuilt": True,
                    "rule_count": len(rows),
                    "vault_sha256": sha,
                    "duration_ms": round((time.perf_counter_ns() - t0) / 1_000_000.0, 3),
                }
            finally:
                conn.close()

    def search(self, query: str, limit: int = 3, domain_hint: Optional[str] = None) -> List[Dict[str, Any]]:
        """Consulta BM25 ponderada sobre FTS5 (sin lanzar fts5: syntax error ante fuzzing hostil)."""
        fts_expr, tokens = _sanitize_fts_query(query)
        k = max(1, min(50, int(limit)))
        if not fts_expr:
            return []

        fetch_limit = max(k * 4, 12)
        hint_low = str(domain_hint or "").strip().lower()
        with self._lock:
            conn = self._connect(readonly=True)
            try:
                rows: List[Tuple[Any, ...]] = []
                try:
                    rows = conn.execute(
                        """
                        SELECT
                            s.rule_id, s.title, s.domain, s.severity, s.tags, s.rule_text,
                            bm25(rules_fts, 2.5, 1.5, 1.2, 1.0) AS raw_bm25
                        FROM rules_fts
                        JOIN rules_store s ON s.rule_id = rules_fts.rule_id
                        WHERE rules_fts MATCH ?
                        ORDER BY raw_bm25 ASC
                        LIMIT ?
                        """,
                        (fts_expr, fetch_limit),
                    ).fetchall()
                except sqlite3.OperationalError as exc:
                    _LOG.debug("FTS5 match fallback via LIKE (%s)", exc)
                    rows = []

                if not rows and tokens:
                    short_tok = f"%{tokens[0]}%"
                    rows = conn.execute(
                        """
                        SELECT rule_id, title, domain, severity, tags, rule_text, -1.0 AS raw_bm25
                        FROM rules_store
                        WHERE LOWER(title) LIKE ? OR LOWER(tags) LIKE ? OR LOWER(rule_text) LIKE ?
                        LIMIT ?
                        """,
                        (short_tok, short_tok, short_tok, fetch_limit),
                    ).fetchall()

                ranked: List[Dict[str, Any]] = []
                for rid, title, domain, severity, tags, rtext, raw_bm25 in rows:
                    score = round(max(0.0001, -float(raw_bm25)), 4)
                    if hint_low and hint_low in str(domain).lower():
                        score = round(score * 1.25, 4)
                    ranked.append({
                        "rule_id": str(rid),
                        "title": str(title),
                        "domain": str(domain),
                        "severity": str(severity),
                        "tags": str(tags),
                        "rule_text": str(rtext),
                        "bm25_score": score,
                    })
                ranked.sort(key=lambda item: (-item["bm25_score"], item["rule_id"]))
                return ranked[:k]
            finally:
                conn.close()
