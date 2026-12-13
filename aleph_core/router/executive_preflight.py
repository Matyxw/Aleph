"""
Controlador Ejecutivo Pre-Flight de El Aleph (Ronda 6):
- Matriz de Decisión Multivariable (Pareto 6 Ejes) determinista (< 50 ms, 0 tokens LLM).
- Autoconciencia JIT de herramientas (perfil sovereign 12 tools + patrón BM25 discover).
- Auto-Recall Top-3 de reglas activas Bitácora / CANONICAL_RULES sin cargar research_archive.
- Síntesis compacta executive_brief <= 320 tokens BPE (sin Context Rot).
"""
from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from aleph_core.router.cost_router import SovereignCostRouter
from aleph_core.router.dispatcher import estimate_bpe_tokens

_LOG = logging.getLogger(__name__)

SOVEREIGN_12_TOOLS: Tuple[str, ...] = (
    "aleph_verify_and_repair",
    "aleph_apply_semantic_patch",
    "aleph_run_optimality_tournament",
    "aleph_bitacora_query_hipporag2_ppr",
    "aleph_bitacora_enforce_pre_turn_gate",
    "aleph_bitacora_learn_experiential_rule",
    "aleph_omega_dgm_alphaevolve_self_improve",
    "aleph_bitacora_vault_status_and_telemetry",
    "aleph_prove_omega_continual_self_improvement_hipporag2_titans_zero_forgetting_and_bitacora_vault",
    "aleph_analyze_interprocedural_taint",
    "aleph_verify_deep_supabase_rls",
    "aleph_discover_or_invoke",
)

_BASELINE_RULES: Tuple[Dict[str, str], ...] = (
    {"rule_id": "REG-001", "category": "Seguridad", "directive": "Validar contratos AST/Z3 y guardas antes de ejecutar."},
    {"rule_id": "REG-002", "category": "Routing", "directive": "Routing asimétrico Tier 0..3 ($0 en Gemini 4)."},
    {"rule_id": "REG-006", "category": "Código", "directive": "Exigir terminación en bucles y cero except silencioso."},
    {"rule_id": "REG-007", "category": "Arquitectura", "directive": "Torneo Pareto: implementar solución SOTA #1."},
)

_DESTRUCTIVE_RE = re.compile(
    r"\b(?:rm\s+-rf|drop\s+table|truncate\s+table|delete\s+from|git\s+push\s+--force|format\s+[a-z]:)\b",
    re.IGNORECASE,
)

_UI_FILE_EXTS = (".html", ".css", ".scss", ".tsx", ".jsx", ".vue", ".svelte", ".astro")
_UI_INTENT_RE = re.compile(
    r"(?:\b(?:ui|ux|frontend|interfaz|dise[nñ]o|design|landing|dashboard|componente|css|html|scss|"
    r"tailwind|react|next\.?js|svelte|astro|solidjs|three\.?js|webgl|webgpu|glsl|shader|"
    r"gsap|lenis|figma|oklch|wcag|bento|swiftui|flutter|portfolio|awwwards|soty|"
    r"keyframes|viewport)\b|p[aá]gina\s+web|web\s+app)",
    re.IGNORECASE,
)
_AVANT_GARDE_RE = re.compile(
    r"\b(?:awwwards|soty|lujo|luxury|inmersiv|immersive|webgl|webgpu|glsl|shader|"
    r"three\.?js|r3f|gsap|lenis|scrolltrigger|portfolio|lanzamiento|launch|3d)\b",
    re.IGNORECASE,
)
_HYPER_SPEED_RE = re.compile(
    r"\b(?:trading|terminal|orderbook|m[eé]dic|clinic|telemetr|baja\s+latencia|"
    r"low\s+latency|sub-ms|high\s+density|alta\s+densidad|tabla\s+masiva|monitoring)\b",
    re.IGNORECASE,
)
_OMNISCIENT_INTENT_RE = re.compile(
    r"(?:experto\s+mundial|volvete\s+experto|domina(?:r)?\s+(?:a\s+fondo|el\s+dominio)?|"
    r"investiga(?:r)?\s+a\s+fondo|deep\s+research|estudia(?:r)?\s+todo\s+sobre|"
    r"mastery\s+pack|maestr[ií]a\s+profunda|\bomniscient\b)",
    re.IGNORECASE,
)
_STOP_SUFFIXES = {"de", "del", "la", "el", "los", "las", "y", "o", "en", "con", "para", "por", "a", "si"}


def _clean_word_truncate(text: str, max_chars: int = 58) -> str:
    clean = " ".join(str(text or "").split())
    if len(clean) <= max_chars:
        return clean
    clipped = clean[:max_chars]
    if " " in clipped:
        clipped = clipped.rsplit(" ", 1)[0]
    words = clipped.rstrip(" ,;:-").split(" ")
    while len(words) > 3 and (words[-1].lower().strip(".,;:") in _STOP_SUFFIXES or words[-1].startswith("(")):
        words.pop()
    return " ".join(words).rstrip(" ,;:-(")


def _classify_design_turn(safe_prompt: str, files: List[str]) -> Tuple[bool, Optional[str], Optional[str]]:
    has_ui_file = any(str(f).lower().endswith(_UI_FILE_EXTS) for f in files)
    has_ui_intent = bool(_UI_INTENT_RE.search(safe_prompt))
    if not (has_ui_file or has_ui_intent):
        return False, None, None
    if _AVANT_GARDE_RE.search(safe_prompt):
        return True, "AVANT_GARDE_SOTY", "R3F/WebGPU-TSL+HDRI+GSAP+shadcn/@react-bits"
    if _HYPER_SPEED_RE.search(safe_prompt):
        return True, "HYPER_SPEED", "Astro/Svelte5 o SolidJS + CSS @layer Zero-Jank"
    return True, "ELITE_PRODUCT", "React19+OKLCH+shadcn/@react-bits+Spring"


def _tokenize(text: str) -> set:
    if not text:
        return set()
    return set(re.findall(r"[a-z0-9_]{3,}", text.lower()))


_COMPLEX_WORKFLOW_RE = re.compile(
    r"(?:\b(?:multi-?tenant|facturaci[oó]n|billing|arquitectura|architecture|migraci[oó]n|migration|"
    r"distribuid[oa]|distributed|sistema\s+completo|full\s+system|refactor\s+transversal|"
    r"end-to-end|esquema|schema|grill-me|beads?|sincronizaci[oó]n)\b)",
    re.IGNORECASE,
)
_SIMPLE_FIX_RE = re.compile(
    r"(?:\b(?:typo|errata|mensaje\s+de\s+error|pregunta|question|renombr|comentario|docstring|lint\s+fix)\b)",
    re.IGNORECASE,
)


def _scan_context_and_oos(root_path: Path, prompt_tokens: set) -> Tuple[List[str], List[str]]:
    ctx_hits: List[str] = []
    oos_hits: List[str] = []

    def _read_lines_cached(file_path: Path) -> List[str]:
        if not file_path.is_file():
            return []
        fp_str = str(file_path)
        sig = _ep_file_sig(fp_str)
        ckey = f"ctxtxt:{fp_str}"
        ce = _EP_DB_ROWS_CACHE.get(ckey)
        if ce is not None and ce[0] == (sig, None):
            return [x["s"] for x in ce[1]]
        try:
            lines_ok = [ln.strip() for ln in file_path.read_text(encoding="utf-8").splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
            if len(_EP_DB_ROWS_CACHE) >= 128:
                _EP_DB_ROWS_CACHE.clear()
            _EP_DB_ROWS_CACHE[ckey] = ((sig, None), [{"s": s} for s in lines_ok])
            return lines_ok
        except OSError as exc:
            _LOG.debug("Context/OOS scan skipped for %s: %s", file_path, exc)
            return []

    def _match_bullets(file_path: Path, max_hits: int = 3) -> List[str]:
        scored: List[Tuple[int, str]] = []
        for st in _read_lines_cached(file_path):
            overlap = len(prompt_tokens & _tokenize(st))
            if overlap > 0:
                scored.append((overlap, st.lstrip("- ").strip()[:110]))
        scored.sort(key=lambda x: (-x[0], x[1]))
        return [txt for _, txt in scored[:max_hits]]

    ctx_hits = _match_bullets(root_path / "CONTEXT.md", max_hits=3)
    oos_dir = root_path / ".out-of-scope"
    if oos_dir.is_dir():
        for md_file in sorted(oos_dir.glob("*.md"))[:3]:
            oos_hits.extend(_match_bullets(md_file, max_hits=2))
            if len(oos_hits) >= 3:
                break
    return ctx_hits[:3], oos_hits[:3]


def _classify_spec_workflow(prompt_lower: str, files: List[str]) -> str:
    complex_matches = _COMPLEX_WORKFLOW_RE.findall(prompt_lower)
    is_simple = bool(_SIMPLE_FIX_RE.search(prompt_lower)) and len(files) <= 1 and len(complex_matches) == 0
    if is_simple:
        return "DIRECT_EXECUTION"
    if len(files) > 1 or len(set(m.lower() for m in complex_matches)) >= 2:
        return "ADAPTIVE_SPEC_GRILL_TDD"
    if any(k in prompt_lower for k in ("multi-tenant", "sistema completo", "refactor transversal", "arquitectura nueva")):
        return "ADAPTIVE_SPEC_GRILL_TDD"
    return "DIRECT_EXECUTION"


def _load_candidate_rules(root_path: Path, prompt_lower: str = "", limit: int = 3) -> List[Dict[str, str]]:
    from aleph_core.config import get_runtime_dir

    if root_path is None:
        return [dict(r) for r in _BASELINE_RULES]
    collected: Dict[str, Dict[str, str]] = {}
    rt_dir = get_runtime_dir(str(root_path))

    vault_file = Path(os.path.join(str(root_path), ".aleph", "BITACORA_MASTER_VAULT_V33.json"))
    if vault_file.is_file():
        try:
            from aleph_core.memory.bitacora_fts import BitacoraFTSIndex

            fts_db_p = os.path.join(rt_dir, "bitacora_fts.db")
            inst_key = (fts_db_p, str(root_path))
            fts = _EP_FTS_INSTANCES.get(inst_key)
            if fts is None or not os.path.isfile(fts_db_p):
                fts = BitacoraFTSIndex(db_path=fts_db_p, repo_root=str(root_path))
                if len(_EP_FTS_INSTANCES) >= 16:
                    _EP_FTS_INSTANCES.clear()
                _EP_FTS_INSTANCES[inst_key] = fts
            fts_sig = (_ep_file_sig(str(vault_file)), _ep_file_sig(fts.db_path))
            fts_cache_key = f"fts:{fts.db_path}"
            if _EP_DB_ROWS_CACHE.get(fts_cache_key) != (fts_sig, []):
                fts.ensure_indexed(str(vault_file))
                fts_sig = (_ep_file_sig(str(vault_file)), _ep_file_sig(fts.db_path))
                _EP_DB_ROWS_CACHE[fts_cache_key] = (fts_sig, [])
            domain_hint = None
            if any(k in prompt_lower for k in ("rls", "supabase", "postgres", "sql")):
                domain_hint = "postgresql"
            elif any(k in prompt_lower for k in ("z3", "smt", "ast")):
                domain_hint = "verific"
            elif any(k in prompt_lower for k in ("css", "html", "react", "ui")):
                domain_hint = "ui"
            q_key = f"r:{fts.db_path}:{domain_hint or ''}:{prompt_lower[:80]}"
            q_hit = _EP_DB_ROWS_CACHE.get(q_key)
            if q_hit is not None and q_hit[0] == fts_sig:
                hits = q_hit[1]
            else:
                hits = fts.search(prompt_lower or "verificacion formal z3 seguridad", limit=max(limit, 5), domain_hint=domain_hint)
                if len(_EP_DB_ROWS_CACHE) >= 128:
                    _EP_DB_ROWS_CACHE.clear()
                _EP_DB_ROWS_CACHE[q_key] = (fts_sig, hits)
            for h in hits:
                rid = str(h.get("rule_id", ""))
                collected[rid] = {
                    "rule_id": rid,
                    "category": str(h.get("domain", "bitacora")),
                    "directive": _clean_word_truncate(str(h.get("title") or h.get("rule_text") or ""), 180),
                    "_bm25": str(h.get("bm25_score", 1.0)),
                }
        except Exception as exc:
            _LOG.debug("BitacoraFTSIndex recall skipped: %s", exc)

    if not collected:
        for base_r in _BASELINE_RULES:
            bid = str(base_r.get("rule_id", ""))
            collected[bid] = dict(base_r)
        canon_file = Path(os.path.join(str(root_path), ".aleph", "rules", "CANONICAL_RULES.json"))
        if canon_file.exists():
            try:
                raw = json.loads(canon_file.read_text(encoding="utf-8"))
                for item in raw.get("rules", []):
                    if isinstance(item, dict) and item.get("id"):
                        rid = str(item.get("id", ""))
                        collected[rid] = {
                            "rule_id": rid,
                            "category": str(item.get("category", "governance")),
                            "directive": str(item.get("directive", item.get("title", "")))[:180],
                        }
            except Exception as exc:
                _LOG.debug("Skipping canonical rules load: %s", exc)

    evo_db = Path(os.path.join(rt_dir, "session_evolution.db"))
    if evo_db.exists():
        evo_str = str(evo_db)
        evo_sig = (_ep_file_sig(evo_str), _ep_file_sig(evo_str + "-wal"))
        evo_key = f"evo:{evo_str}"
        cached_evo = _EP_DB_ROWS_CACHE.get(evo_key)
        if cached_evo is not None and cached_evo[0] == evo_sig:
            for item_d in cached_evo[1]:
                collected[str(item_d.get("rule_id", ""))] = dict(item_d)
        else:
            conn = None
            evo_items: List[Dict[str, Any]] = []
            try:
                uri_evo = evo_db.resolve().as_uri() + "?mode=ro"
                conn = sqlite3.connect(uri_evo, uri=True, timeout=1.0)
                rows = conn.execute(
                    "SELECT rule_id, category, if_condition, then_action FROM algorithmic_rules "
                    "WHERE status = 'Activa' ORDER BY confidence DESC, hit_count DESC LIMIT 24"
                ).fetchall()
                for row in rows:
                    rid = str(row[0])
                    entry_d = {
                        "rule_id": rid,
                        "category": str(row[1]),
                        "directive": _clean_word_truncate(str(row[3] or row[2]), 120),
                    }
                    evo_items.append(entry_d)
                    collected[rid] = dict(entry_d)
                _EP_DB_ROWS_CACHE[evo_key] = (evo_sig, evo_items)
            except Exception as exc:
                _LOG.debug("Skipping runtime evolution db recall: %s", exc)
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception as close_exc:
                        _LOG.debug("Close sqlite error ignored: %s", close_exc)
    return list(collected.values())


def _recall_top_rules(prompt_lower: str, root_path: Path, limit: int = 3) -> List[Dict[str, str]]:
    q_tokens = _tokenize(prompt_lower)
    rules = _load_candidate_rules(root_path, prompt_lower=prompt_lower, limit=limit)
    scored: List[Tuple[float, str, Dict[str, str]]] = []
    for r in rules:
        if "_bm25" in r:
            score = float(r["_bm25"]) * 10.0 + len(q_tokens & _tokenize(r.get("directive", "").lower()))
        else:
            blob = f"{r.get('rule_id', '')} {r.get('category', '')} {r.get('directive', '')}".lower()
            overlap = len(q_tokens & _tokenize(blob))
            bonus = 1 if r.get("rule_id") in ("REG-001", "REG-006", "REG-007") else 0
            score = float(overlap * 10 + bonus)
        scored.append((score, str(r.get("rule_id", "")), r))
    scored.sort(key=lambda item: (-item[0], item[1]))
    top: List[Dict[str, str]] = []
    for _, _, r in scored[: max(1, limit)]:
        top.append({
            "rule_id": str(r.get("rule_id", "")),
            "category": str(r.get("category", "")),
            "directive": _clean_word_truncate(str(r.get("directive", "")), 140),
        })
    return top


def _select_jit_tools(
    prompt_lower: str,
    changed_files: List[str],
    is_design_turn: bool = False,
) -> Tuple[List[str], Optional[str]]:
    selected: List[str] = []
    bm25_hint: Optional[str] = None

    def _add(name: str) -> None:
        if name in SOVEREIGN_12_TOOLS and name not in selected:
            selected.append(name)

    if is_design_turn:
        _add("aleph_discover_or_invoke")
        bm25_hint = "aleph_visual_browser_audit visual_audit"
    if any(k in prompt_lower for k in ("rls", "supabase", "postgres", "sql", "ddl", "schema", "migration")):
        _add("aleph_verify_deep_supabase_rls")
    if any(k in prompt_lower for k in ("taint", "ssrf", "xss", "security", "seguridad", "injection", "auth", "token", "secret")):
        _add("aleph_analyze_interprocedural_taint")
        _add("aleph_bitacora_enforce_pre_turn_gate")
    if any(k in prompt_lower for k in ("z3", "smt", "bug", "error", "fix", "repar", "fail", "contract", "invariant", "verify", "test")):
        _add("aleph_verify_and_repair")
    if any(k in prompt_lower for k in ("refactor", "patch", "edit", "modif", "cambiar", "implement")):
        _add("aleph_apply_semantic_patch")
    if any(k in prompt_lower for k in ("arquitect", "sota", "pareto", "optim", "compar", "benchmark", "strategy")):
        _add("aleph_run_optimality_tournament")
    if any(k in prompt_lower for k in ("gepa", "learn", "evol", "bitacora", "regla", "rule", "memory")):
        _add("aleph_bitacora_query_hipporag2_ppr")
        _add("aleph_omega_dgm_alphaevolve_self_improve")
    if not is_design_turn and any(k in prompt_lower for k in ("fsm", "ledger", "equivalence")):
        _add("aleph_discover_or_invoke")
        bm25_hint = "relational_equivalence | fsm_ledger"

    if changed_files and "aleph_verify_and_repair" not in selected:
        _add("aleph_verify_and_repair")
    if not selected:
        _add("aleph_bitacora_enforce_pre_turn_gate")
        _add("aleph_verify_and_repair")
    return selected[:4], bm25_hint


_TASTE_AXES: Tuple[str, ...] = (
    "wcag_contrast", "apca_contrast", "grid_discipline", "measure_rhythm",
    "gestalt_spacing", "token_consistency", "asymmetry", "glare_restraint",
    "ethical_clarity", "spectral_balance", "motion_snappiness", "cognitive_density",
)
_PACK_STOP = frozenset({"and", "or", "not", "near", "the", "for", "with", "del", "las", "los", "una", "uno"})


def _recall_sovereign_taste(design_mode: Optional[str], taste_path: Optional[str] = None, min_clicks: int = 3) -> Dict[str, Any]:
    """Lee gusto soberano read-only (stdlib pura, 0 import de numpy)."""
    path = taste_path or os.environ.get("ALEPH_OMNISCIENT_TASTE_PATH", "").strip() or os.path.join(os.path.expanduser("~"), ".aleph", "omniscient", "taste_profile.json")
    if not os.path.isfile(path):
        return {}
    sig = _ep_file_sig(path)
    t_key = f"taste:{path}:{design_mode or 'GLOBAL'}:{min_clicks}"
    tc = _EP_DB_ROWS_CACHE.get(t_key)
    if tc is not None and tc[0][0] == sig and tc[1]:
        return dict(tc[1][0])
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception as exc:
        _LOG.debug("Taste read skipped (%s): %s", path, exc)
        return {}
    if not isinstance(data, dict):
        return {}
    clicks = data.get("clicks")
    pg = data.get("posterior_global") if isinstance(data.get("posterior_global"), dict) else {}
    n_clicks = len(clicks) if isinstance(clicks, list) else int(pg.get("click_count") or pg.get("n_clicks") or 0)
    if n_clicks < int(min_clicks):
        cold = {"active": False, "n_clicks": n_clicks}
        _EP_DB_ROWS_CACHE[t_key] = ((sig, None), [cold])
        return cold
    used_ctx, mu_raw = "GLOBAL", pg.get("mu")
    ctx_map = data.get("context_posteriors")
    if design_mode and isinstance(ctx_map, dict) and isinstance(ctx_map.get(design_mode), dict):
        cmu = ctx_map[design_mode].get("mu")
        if isinstance(cmu, list) and len(cmu) >= len(_TASTE_AXES):
            mu_raw, used_ctx = cmu, str(design_mode)
    if not isinstance(mu_raw, list) or not mu_raw:
        return {"active": False, "n_clicks": n_clicks}
    pos = sorted(((float(mu_raw[i]), ax) for i, ax in enumerate(_TASTE_AXES) if i < len(mu_raw) and float(mu_raw[i]) > 0.15), key=lambda it: (-it[0], it[1]))
    neg = sorted(((float(mu_raw[i]), ax) for i, ax in enumerate(_TASTE_AXES) if i < len(mu_raw) and float(mu_raw[i]) < -0.15), key=lambda it: (it[0], it[1]))
    top_pos, avoid = [a for _, a in pos[:2]], [a for _, a in neg[:1]]
    parts = (["prefer " + ",".join(top_pos)] if top_pos else []) + (["avoid " + avoid[0]] if avoid else [])
    hint = " ".join(("; ".join(parts) if parts else f"{used_ctx} calibrated ({n_clicks} clicks)").split()[:14])
    res = {"active": True, "n_clicks": n_clicks, "context": used_ctx, "top_preferences": top_pos, "avoid": avoid, "brief_hint": hint}
    if len(_EP_DB_ROWS_CACHE) >= 32:
        _EP_DB_ROWS_CACHE.clear()
    _EP_DB_ROWS_CACHE[t_key] = ((sig, None), [res])
    return dict(res)


def _recall_omniscient_domain_packs(prompt: str, packs_root: Optional[str] = None, limit: int = 2) -> List[Dict[str, Any]]:
    """Consulta Domain Mastery Packs via ?immutable=1 sin escribir en disco."""
    root = packs_root or os.environ.get("ALEPH_OMNISCIENT_PACKS_DIR", "").strip() or os.path.join(os.path.expanduser("~"), ".aleph", "omniscient", "packs")
    if not os.path.isdir(root):
        return []
    toks: List[str] = []
    for tok in re.findall(r"[0-9A-Za-z_]{2,}", str(prompt or "").lower()):
        if tok not in _PACK_STOP and tok not in toks:
            toks.append(tok)
        if len(toks) >= 8:
            break
    if not toks:
        return []
    expr = " OR ".join(f'"{t}"' for t in toks)
    try:
        subdirs = sorted(d.name for d in os.scandir(root) if d.is_dir(follow_symlinks=False))[:20]
    except OSError as exc:
        _LOG.debug("Packs scan skipped (%s): %s", root, exc)
        return []
    combined: List[Tuple[float, Dict[str, Any]]] = []
    for slug in subdirs:
        dbp = os.path.join(root, slug, "index.sqlite")
        if not os.path.isfile(dbp):
            continue
        p_sig, p_key = (_ep_file_sig(dbp), None), f"pack:{dbp}:{expr}"
        pc = _EP_DB_ROWS_CACHE.get(p_key)
        if pc is not None and pc[0] == p_sig:
            combined.extend((float(d.get("score", 0.0)), dict(d)) for d in pc[1])
            continue
        conn: Optional[sqlite3.Connection] = None
        slug_hits: List[Dict[str, Any]] = []
        try:
            conn = sqlite3.connect(Path(dbp).resolve().as_uri() + "?immutable=1", uri=True, timeout=0.5)
            for r in conn.execute("SELECT doc_id, url, tier, substr(body, 1, 140), bm25(pack_fts) FROM pack_fts WHERE pack_fts MATCH ? ORDER BY bm25(pack_fts) ASC LIMIT 2", (expr,)).fetchall():
                hd = {"domain_slug": slug, "doc_id": str(r[0]), "url": str(r[1]), "tier": int(r[2]), "snippet": " ".join(str(r[3] or "").split())[:140], "score": round(float(r[4]), 4)}
                slug_hits.append(hd)
                combined.append((float(r[4]), dict(hd)))
            if len(_EP_DB_ROWS_CACHE) >= 32:
                _EP_DB_ROWS_CACHE.clear()
            _EP_DB_ROWS_CACHE[p_key] = (p_sig, slug_hits)
        except Exception as exc:
            _LOG.debug("Pack FTS skipped (%s): %s", slug, exc)
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception as close_exc:
                    _LOG.debug("Pack SQLite close skipped: %s", close_exc)
    combined.sort(key=lambda item: (item[0], item[1]["domain_slug"], item[1]["doc_id"]))
    return [item[1] for item in combined[: max(1, int(limit))]]


def _recall_promoted_instincts(
    prompt_tokens: List[str],
    root_path: Path,
    limit: int = 2,
) -> List[Dict[str, Any]]:
    """Consulta en modo strictly read-only instintos promovidos (>=0.80) sin crear archivos en disco."""
    import sqlite3
    from aleph_core.config import get_runtime_dir

    env_db = os.environ.get("ALEPH_INSTINCTS_DB", "").strip()
    instincts_db = env_db if env_db else os.path.join(get_runtime_dir(str(root_path)), "instincts.db")
    if not os.path.isfile(instincts_db):
        return []

    sig = (_ep_file_sig(instincts_db), _ep_file_sig(instincts_db + "-wal"))
    cache_key = f"inst:{instincts_db}"
    cached_entry = _EP_DB_ROWS_CACHE.get(cache_key)
    rows_dicts: List[Dict[str, Any]]
    if cached_entry is not None and cached_entry[0] == sig:
        rows_dicts = cached_entry[1]
    else:
        conn: Optional[sqlite3.Connection] = None
        try:
            uri = Path(instincts_db).resolve().as_uri() + "?mode=ro"
            conn = sqlite3.connect(uri, uri=True, timeout=0.5)
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT instinct_id, pattern_sig, domain, rule_text, confidence, confirmations
                FROM instincts
                WHERE status = 'promoted' AND confidence >= 0.80
                """
            ).fetchall()
            rows_dicts = [dict(r) for r in rows]
        except Exception as exc:
            _LOG.debug("Instincts recall skipped: %s", exc)
            return []
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception as close_exc:
                    _LOG.debug("Instincts SQLite close skipped: %s", close_exc)
        if len(_EP_DB_ROWS_CACHE) >= 32:
            _EP_DB_ROWS_CACHE.clear()
        _EP_DB_ROWS_CACHE[cache_key] = (sig, rows_dicts)

    if not rows_dicts:
        return []

    p_toks = set(prompt_tokens)
    scored: List[Tuple[float, float, Dict[str, Any]]] = []
    for r in rows_dicts:
        blob = f"{r.get('domain', '')} {r.get('pattern_sig', '')} {r.get('rule_text', '')}".lower().replace("_", " ").replace("-", " ")
        r_toks = set(_tokenize(blob))
        overlap = float(len(p_toks & r_toks)) if p_toks else 0.0
        conf = float(r.get("confidence", 0.80))
        scored.append((
            overlap,
            conf,
            {
                "instinct_id": str(r.get("instinct_id", "")),
                "pattern_sig": str(r.get("pattern_sig", "")),
                "domain": str(r.get("domain", "")),
                "rule_text": str(r.get("rule_text", "")),
                "confidence": conf,
                "confirmations": int(r.get("confirmations", 0)),
                "overlap": int(overlap),
            },
        ))
    scored.sort(key=lambda item: (-item[0], -item[1], item[2]["instinct_id"]))
    return [item[2] for item in scored[: max(1, int(limit))]]


_COCHANGE_HEAD_CACHE: Dict[Tuple[str, str, str], List[Dict[str, Any]]] = {}
_EP_DB_ROWS_CACHE: Dict[str, Tuple[Tuple[Optional[Tuple[int, int]], Optional[Tuple[int, int]]], List[Dict[str, Any]]]] = {}
_EP_FTS_INSTANCES: Dict[Tuple[str, str], Any] = {}


def _ep_file_sig(path: str) -> Optional[Tuple[int, int]]:
    try:
        st = os.stat(path)
        return (int(st.st_mtime_ns), int(st.st_size))
    except OSError:
        return None


def _read_git_head_fast(root_path: Path) -> str:
    head_file = root_path / ".git" / "HEAD"
    if not head_file.is_file():
        return ""
    try:
        raw = head_file.read_text(encoding="utf-8", errors="ignore").strip()
        if raw.startswith("ref: "):
            ref_path = root_path / ".git" / raw[5:].strip()
            if ref_path.is_file():
                return ref_path.read_text(encoding="utf-8", errors="ignore").strip()
        return raw
    except OSError:
        return ""


def _recall_bitemporal_facts(
    prompt_tokens: List[str],
    root_path: Path,
    limit: int = 2,
) -> List[Dict[str, Any]]:
    """Consulta en modo ?mode=ro hechos bitemporales vigentes sin crear DB si no existe."""
    import sqlite3
    from aleph_core.config import get_runtime_dir

    env_db = os.environ.get("ALEPH_CLOUD_MEMORY_DB", "").strip()
    db_path = env_db if env_db else os.path.join(get_runtime_dir(str(root_path)), "cloud_memory_cache.db")
    if not os.path.isfile(db_path):
        return []

    sig = (_ep_file_sig(db_path), _ep_file_sig(db_path + "-wal"))
    cache_key = f"facts:{db_path}"
    cached_entry = _EP_DB_ROWS_CACHE.get(cache_key)
    rows_dicts: List[Dict[str, Any]]
    if cached_entry is not None and cached_entry[0] == sig:
        rows_dicts = cached_entry[1]
    else:
        conn: Optional[sqlite3.Connection] = None
        try:
            uri = Path(db_path).resolve().as_uri() + "?mode=ro"
            conn = sqlite3.connect(uri, uri=True, timeout=1.0)
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT fact_id, entity, relation, value_text, confidence
                FROM temporal_facts
                WHERE valid_until IS NULL
                ORDER BY confidence DESC, valid_from DESC
                LIMIT 40
                """
            ).fetchall()
            rows_dicts = [dict(r) for r in rows]
        except Exception as exc:
            _LOG.debug("Bitemporal facts recall skipped: %s", exc)
            return []
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception as close_exc:
                    _LOG.debug("Facts SQLite close skipped: %s", close_exc)
        if len(_EP_DB_ROWS_CACHE) >= 32:
            _EP_DB_ROWS_CACHE.clear()
        _EP_DB_ROWS_CACHE[cache_key] = (sig, rows_dicts)

    if not rows_dicts:
        return []

    p_toks = set(prompt_tokens)
    scored: List[Tuple[float, float, Dict[str, Any]]] = []
    for rd in rows_dicts:
        blob = f"{rd.get('entity', '')} {rd.get('relation', '')} {rd.get('value_text', '')}".lower().replace("_", " ").replace("-", " ")
        r_toks = set(_tokenize(blob))
        overlap = float(len(p_toks & r_toks)) if p_toks else 0.0
        conf = float(rd.get("confidence", 0.85))
        scored.append((
            overlap,
            conf,
            {
                "fact_id": str(rd.get("fact_id", "")),
                "entity": str(rd.get("entity", "")),
                "relation": str(rd.get("relation", "")),
                "value_text": str(rd.get("value_text", "")),
                "confidence": conf,
                "overlap": int(overlap),
            },
        ))
    scored.sort(key=lambda item: (-item[0], -item[1], item[2]["fact_id"]))
    return [item[2] for item in scored[: max(1, int(limit))]]


def _recall_git_cochange_hints(
    root_path: Path,
    changed_files: List[str],
    top_k: int = 3,
) -> List[Dict[str, Any]]:
    """Devuelve archivos acoplados históricamente al archivo cambiado (cacheado por HEAD)."""
    if not changed_files or not (root_path / ".git").exists():
        return []
    raw_first = str(changed_files[0] or "").replace("\\", "/").lstrip("./")
    if not raw_first:
        return []
    head_sha = _read_git_head_fast(root_path)
    cache_key = (str(root_path), head_sha, raw_first)
    cached = _COCHANGE_HEAD_CACHE.get(cache_key)
    if cached is not None:
        return list(cached)

    try:
        from aleph_core.router.polyglot_lsp import compute_git_cochange_graph

        rep = compute_git_cochange_graph(
            str(root_path),
            max_commits=80,
            target_file=raw_first,
            top_k=top_k,
        )
        coupled = [
            c for c in rep.get("coupled_files", [])
            if float(c.get("p_given_target", 0.0)) >= 0.40
        ]
    except Exception as exc:
        _LOG.debug("Cochange recall skipped: %s", exc)
        coupled = []

    if len(_COCHANGE_HEAD_CACHE) >= 128:
        _COCHANGE_HEAD_CACHE.clear()
    _COCHANGE_HEAD_CACHE[cache_key] = list(coupled)
    return coupled


class ExecutivePreflight:
    """Controlador Ejecutivo Pre-Flight con Matriz Pareto 6 Ejes, Autoconciencia JIT y Auto-Recall Bitácora."""

    MAX_BRIEF_BPE_TOKENS = 320

    @classmethod
    def analyze(
        cls,
        prompt: str,
        repo_root: Optional[str] = None,
        changed_files: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        t0 = time.perf_counter_ns()
        safe_prompt = "" if prompt is None else str(prompt)
        prompt_lower = safe_prompt.lower()
        files = [str(f) for f in (changed_files or [])]
        root_path = Path(repo_root) if repo_root else Path(__file__).resolve().parents[2]

        alloc = SovereignCostRouter.allocate_dag_compute({"prompt": safe_prompt}, total_token_budget=4096)
        node_alloc = alloc.get("allocations", {}).get("prompt", {})
        tier = str(node_alloc.get("tier", "TIER_2_LIGHTWEIGHT_SOVEREIGN"))
        selected_model = str(node_alloc.get("selected_model", "gemini-4-neon"))
        variant = str(node_alloc.get("gemini4_variant", "Neon"))
        token_budget = int(node_alloc.get("token_budget", 1536))
        entropy_bits = float(node_alloc.get("shannon_entropy_bits", 0.0))

        is_destructive = bool(_DESTRUCTIVE_RE.search(safe_prompt))
        is_urgent = any(k in prompt_lower for k in ("rápido", "rapido", "urgente", "hotfix", "asap", "quick", "ahora"))
        is_deep = any(k in prompt_lower for k in ("z3", "rls", "arquitect", "pareto", "distrib", "concurren", "dag", "sota", "security"))

        if is_destructive:
            risk_level = "HIGH_CRITICAL_CHECKPOINT"
        elif files or is_deep:
            risk_level = "MEDIUM_GUARDED"
        else:
            risk_level = "LOW_SAFE"

        if len(files) > 3 or any(k in prompt_lower for k in ("multi", "dag", "worktree", "distrib", "pipeline", "repo")):
            scalability_scope = "DISTRIBUTED_DAG_WORKTREE"
        elif len(files) >= 1 or any(k in prompt_lower for k in ("archivo", "módulo", "modulo", "refactor", "module", "hook")):
            scalability_scope = "MULTI_FILE_MODULE"
        else:
            scalability_scope = "SINGLE_SYMBOL_LOCAL"

        if is_urgent and not is_destructive and not is_deep:
            time_urgency, urgency_score = "FAST_DIRECT", 0.90
        elif is_deep or scalability_scope == "DISTRIBUTED_DAG_WORKTREE":
            time_urgency, urgency_score = "DEEP_VERIFIED", 0.45
        else:
            time_urgency, urgency_score = "BALANCED_ITERATIVE", 0.65

        if risk_level == "LOW_SAFE" and tier == "TIER_0_DETERMINISTIC_AST_CAS":
            quality_gate = "AST_SMOKE"
            opp_cost = "SKIP_HEAVY_PROVERS"
            discarded = ["full_repo_z3_scan", "multi_agent_tournament"]
        elif scalability_scope == "DISTRIBUTED_DAG_WORKTREE" or "sota" in prompt_lower or "pareto" in prompt_lower:
            quality_gate = "FULL_Z3_CEGIS_AND_PARETO"
            opp_cost = "FULL_FORMAL_INVESTMENT"
            discarded = ["unverified_fast_patch"]
        else:
            quality_gate = "INCREMENTAL_Z3_GIT_GATE"
            opp_cost = "SELECTIVE_INCREMENTAL_VERIFY"
            discarded = ["research_archive_full_scan"]

        if is_destructive:
            execution_strategy = "GUARDED_HUMAN_CHECKPOINT"
        elif tier == "TIER_0_DETERMINISTIC_AST_CAS" and risk_level == "LOW_SAFE":
            execution_strategy = "DIRECT_TIER0_FAST_PATH"
        elif quality_gate == "FULL_Z3_CEGIS_AND_PARETO":
            execution_strategy = "DAG_WORKTREE_PARETO_TOURNAMENT"
        else:
            execution_strategy = "PROACTIVE_SOVEREIGN_VERIFIED"

        pareto_matrix_6d: Dict[str, Any] = {
            "time_urgency": {"mode": time_urgency, "score": urgency_score},
            "compute_tier": {
                "tier": tier,
                "selected_model": selected_model,
                "variant": variant,
                "token_budget": token_budget,
                "shannon_entropy_bits": entropy_bits,
            },
            "quality_gate": quality_gate,
            "opportunity_cost": {"mode": opp_cost, "discarded_steps": discarded},
            "scalability_scope": scalability_scope,
            "risk_level": {
                "level": risk_level,
                "requires_human_confirmation": is_destructive,
            },
        }

        is_design_turn, design_mode, design_stack_hint = _classify_design_turn(safe_prompt, files)
        is_omniscient_turn = bool(_OMNISCIENT_INTENT_RE.search(safe_prompt))
        tools_selected, bm25_hint = _select_jit_tools(prompt_lower, files, is_design_turn=is_design_turn)
        recalled_rules = _recall_top_rules(prompt_lower, root_path, limit=3)
        prompt_tokens = _tokenize(prompt_lower)
        promoted_instincts_recalled = _recall_promoted_instincts(prompt_tokens, root_path, limit=2)
        bitemporal_facts_recalled = _recall_bitemporal_facts(prompt_tokens, root_path, limit=2)
        cochange_coupled_files = _recall_git_cochange_hints(root_path, files, top_k=3)
        context_glossary_hits, out_of_scope_constraints = _scan_context_and_oos(root_path, prompt_tokens)
        spec_workflow_mode = _classify_spec_workflow(prompt_lower, files)
        taste_info: Dict[str, Any] = _recall_sovereign_taste(design_mode) if is_design_turn else {}
        pack_hits = _recall_omniscient_domain_packs(safe_prompt, limit=2)

        rule_tags = "; ".join(
            f"{r.get('rule_id')}: {_clean_word_truncate(str(r.get('directive', '')), 48)}" for r in recalled_rules
        )
        tools_csv = ", ".join(tools_selected)
        discover_note = f" | BM25:{bm25_hint}" if bm25_hint else ""
        brief_lines = [
            f"[EXEC] strategy={execution_strategy} | tier={variant}({selected_model}) | gate={quality_gate}",
            f"[PARETO-6D] urgency={time_urgency} scope={scalability_scope} risk={risk_level} opp={opp_cost}",
            f"[JIT-TOOLS] {tools_csv}{discover_note}",
            f"[BITACORA-TOP3] {rule_tags}",
        ]
        if taste_info.get("active") and taste_info.get("brief_hint"):
            brief_lines.append(f"[TASTE] {taste_info['brief_hint']}")
        if pack_hits:
            top_pk = pack_hits[0]
            pk_snip = _clean_word_truncate(str(top_pk.get("snippet", "")), 56)
            brief_lines.append(f"[PACK] {top_pk.get('domain_slug', '')}: {pk_snip}")
        if is_omniscient_turn:
            brief_lines.append("[OMNISCIENT] Activar skill omniscient-deep-mastery -> CLI omniscient research -> compilar Domain Pack + RLM drill-down.")
        if promoted_instincts_recalled:
            top_inst = promoted_instincts_recalled[0]
            inst_snip = _clean_word_truncate(str(top_inst.get("rule_text", "")), 64)
            brief_lines.append(f"[INSTINCT] {top_inst.get('domain', 'general')}: {inst_snip}")
        if bitemporal_facts_recalled:
            top_fact = bitemporal_facts_recalled[0]
            val_snip = _clean_word_truncate(str(top_fact.get("value_text", "")), 48)
            brief_lines.append(f"[FACT] {top_fact.get('entity', '')}.{top_fact.get('relation', '')}={val_snip}")
        if cochange_coupled_files:
            top_cc = cochange_coupled_files[0]
            cc_name = os.path.basename(str(top_cc.get("file", "")))
            cc_prob = round(float(top_cc.get("p_given_target", 0.0)), 2)
            brief_lines.append(f"[COCHANGE] {cc_name}(p={cc_prob})")
        if spec_workflow_mode == "ADAPTIVE_SPEC_GRILL_TDD":
            brief_lines.append("[WORKFLOW] grill-me -> spec -> tdd -> bead")
        if context_glossary_hits and spec_workflow_mode == "ADAPTIVE_SPEC_GRILL_TDD":
            ctx_note = _clean_word_truncate(context_glossary_hits[0], 64)
            brief_lines.append(f"[CTX] {ctx_note}")
        if is_design_turn and design_mode:
            if design_mode == "AVANT_GARDE_SOTY":
                skills_tag = "design-taste-frontend+impeccable+awwwards-animations+r3f-skills+threejs-shaders+review-animations"
            elif design_mode == "ELITE_PRODUCT":
                skills_tag = "design-taste-frontend+impeccable+emil-design-eng+review-animations"
            else:
                skills_tag = "design-taste-frontend+impeccable"
            from aleph_core.config import get_runtime_dir

            gene_tag = ""
            evo_db = os.path.join(get_runtime_dir(str(root_path)), "visual_evolution.db")
            if os.path.isfile(evo_db):
                from aleph_core.visual.visual_evolve import recall_elite_genes
                genes = recall_elite_genes(design_mode, limit=1, db_path=evo_db)
                if genes:
                    gene_tag = f" | gene={genes[0].get('visual_paradigm')}@{int(round(float(genes[0].get('elo_rating', 1200.0))))}"
            brief_lines.insert(2, f"[DESIGN] mode={design_mode} | skills={skills_tag} | stack={design_stack_hint}{gene_tag}")
        executive_brief = "\n".join(brief_lines)
        while estimate_bpe_tokens(executive_brief) > cls.MAX_BRIEF_BPE_TOKENS and "\n" in executive_brief:
            lines_cur = executive_brief.splitlines()
            if len(lines_cur[-1]) > 48:
                lines_cur[-1] = _clean_word_truncate(lines_cur[-1], int(len(lines_cur[-1]) * 0.8))
                executive_brief = "\n".join(lines_cur)
            elif len(lines_cur) > 4:
                lines_cur.pop()
                executive_brief = "\n".join(lines_cur)
            else:
                break

        bpe_tokens = estimate_bpe_tokens(executive_brief)
        latency_ms = round((time.perf_counter_ns() - t0) / 1_000_000.0, 3)

        return {
            "pareto_matrix_6d": pareto_matrix_6d,
            "proactive_tools_selected": tools_selected,
            "bitacora_rules_recalled": recalled_rules,
            "promoted_instincts_recalled": promoted_instincts_recalled,
            "bitemporal_facts_recalled": bitemporal_facts_recalled,
            "cochange_coupled_files": cochange_coupled_files,
            "execution_strategy": execution_strategy,
            "spec_workflow_mode": spec_workflow_mode,
            "context_glossary_hits": context_glossary_hits,
            "out_of_scope_constraints": out_of_scope_constraints,
            "is_design_turn": is_design_turn,
            "is_omniscient_turn": is_omniscient_turn,
            "design_mode": design_mode,
            "design_stack_hint": design_stack_hint,
            "sovereign_taste_recalled": taste_info,
            "omniscient_pack_hits": pack_hits,
            "executive_brief": executive_brief,
            "executive_brief_bpe_tokens": bpe_tokens,
            "bm25_discover_pattern": bm25_hint,
            "analysis_latency_ms": latency_ms,
        }
