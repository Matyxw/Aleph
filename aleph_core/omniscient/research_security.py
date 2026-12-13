"""El Aleph R21A: EPC-AW, Chao1, N_eff, Forge, CaMeL, Tether, ERRAND & Runner."""
from __future__ import annotations

import ast
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum, IntEnum
import hashlib
import json
import logging
import math
import os
from pathlib import Path
import re
import site
import sqlite3
import sys
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

from aleph_core.omniscient import get_omniscient_dir

_LOG = logging.getLogger(__name__)
TIER_WEIGHT: Dict[int, float] = {1: 1.0, 2: 0.70, 3: 0.25, 4: 0.0}
_TOK_RE = re.compile(r"[0-9A-Za-z_]{2,}")
_TECH_RE = re.compile(r"(?:0x[0-9a-f]+|\d+\.\d+|rfc\s*\d+|doi:|sha256|def\s+|select\s+|https?://)", re.I)
_FORGE_BAD_MODS = frozenset({"os", "sys", "subprocess", "socket", "urllib", "http", "ctypes", "shutil", "importlib", "pathlib"})
_FORGE_BAD_CALLS = frozenset({"eval", "exec", "compile", "__import__", "open"})
_PTH_SUSPECT_RE = re.compile(r"(?:litellm|posthog|urllib|subprocess|socket|base64|http\.client|requests|ctypes|os\.system|compile\s*\(|exec\s*\(|eval\s*\(|__import__)", re.I)
_EDITABLE_PTH_LINE_RE = re.compile(r"import __editable__[A-Za-z0-9_.\-]+(?:\s*;\s*__editable__[A-Za-z0-9_.\-]+\.install\(\))?")


def _rls_tbl(name: str, cols: str) -> str:
    return (
        f"CREATE TABLE IF NOT EXISTS public.{name} ({cols});"
        f"ALTER TABLE public.{name} ENABLE ROW LEVEL SECURITY;"
        f"ALTER TABLE public.{name} FORCE ROW LEVEL SECURITY;"
        f"CREATE POLICY {name}_owner ON public.{name} FOR ALL USING (auth.uid() = owner_id) WITH CHECK (auth.uid() = owner_id);"
    )


SUPABASE_OMNISCIENT_SQL = "\n".join([
    _rls_tbl("omniscient_campaigns", "id UUID PRIMARY KEY,owner_id UUID NOT NULL,domain_slug TEXT NOT NULL,status TEXT NOT NULL,manifest_sha256 TEXT NOT NULL,updated_at TIMESTAMPTZ NOT NULL DEFAULT now()"),
    _rls_tbl("omniscient_claims", "id UUID PRIMARY KEY,owner_id UUID NOT NULL,campaign_id UUID NOT NULL,claim_text TEXT NOT NULL,tier INT NOT NULL,confidence DOUBLE PRECISION NOT NULL,valid_from TIMESTAMPTZ NOT NULL,valid_until TIMESTAMPTZ,superseded_by UUID"),
    _rls_tbl("omniscient_taste_profiles", "id UUID PRIMARY KEY,owner_id UUID NOT NULL,context_key TEXT NOT NULL,weights_json JSONB NOT NULL,click_count INT NOT NULL,updated_at TIMESTAMPTZ NOT NULL DEFAULT now()"),
    _rls_tbl("aleph_audit_ledger", "id UUID PRIMARY KEY,owner_id UUID NOT NULL,event_kind TEXT NOT NULL,payload_sha256 TEXT NOT NULL,created_at TIMESTAMPTZ NOT NULL DEFAULT now()"),
    "REVOKE UPDATE, DELETE ON public.aleph_audit_ledger FROM authenticated, anon;",
    "CREATE OR REPLACE VIEW public.v_omniscient_active_claims WITH (security_invoker = true, security_barrier = true) AS SELECT id,owner_id,campaign_id,claim_text,tier,confidence,valid_from FROM public.omniscient_claims WHERE valid_until IS NULL;",
])


class NodeState(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    PRUNED = "pruned"
    LEASE_EXPIRED = "lease_expired"


@dataclass
class LegBudget:
    min_tokens: int = 12000
    max_tokens: int = 48000
    min_searches: int = 6
    max_searches: int = 24
    min_rings: int = 2
    max_rings: int = 5


@dataclass
class ResearchLeg:
    leg_id: str
    objective: str
    depth: int = 0
    state: NodeState = NodeState.PENDING
    budget: LegBudget = field(default_factory=LegBudget)
    parent_id: Optional[str] = None
    worker_id: Optional[str] = None
    lease_expires_at: float = 0.0
    tokens_allocated: int = 12000


@dataclass
class ClarificationCandidate:
    question_id: str
    question: str
    is_user_held: bool = True
    voi: float = 0.5
    reversible_steps: int = 4
    avoidable_steps: int = 2
    branch_impact_ratio: float = 0.15


def _norm_entropy(probs: Sequence[float]) -> float:
    pos = [max(0.0, float(p)) for p in probs if float(p) > 0.0]
    tot = sum(pos)
    if tot <= 0.0 or len(pos) <= 1:
        return 0.0
    h = -sum((p / tot) * math.log(max(1e-12, p / tot)) for p in pos)
    return min(1.0, max(0.0, h / math.log(float(len(pos)))))


def evaluate_pre_campaign_gate(candidates: Sequence[ClarificationCandidate], user_held_probs: Sequence[float], ips_plan_diverged: bool = False, tau_entropy: float = 0.25, lambda_fric: float = 0.35, max_questions: int = 3) -> Dict[str, Any]:
    h_norm = _norm_entropy(user_held_probs)
    scored: List[Tuple[float, bool, Dict[str, Any]]] = []
    for c in candidates:
        if not c.is_user_held:
            continue
        e_q = 1.0 - min(20.0, max(0.0, float(c.reversible_steps))) / 20.0
        w_q = 1.0 - min(10.0, max(0.0, float(c.avoidable_steps))) / 10.0
        c_user = 1.0 + e_q + w_q
        net = float(c.voi) - float(lambda_fric) * c_user
        mand = float(c.branch_impact_ratio) >= 0.30
        if net > 0.0 or mand:
            scored.append((net, mand, {"question_id": c.question_id, "question": c.question, "net_gain": round(net, 4), "c_user": round(c_user, 4), "mandatory": mand}))
    scored.sort(key=lambda x: (x[1], x[0]), reverse=True)
    picked = [x[2] for x in scored[: max(1, int(max_questions))]]
    mandatory = any(bool(q["mandatory"]) for q in picked) or (bool(ips_plan_diverged) and h_norm >= tau_entropy and len(picked) > 0)
    return {"should_ask": len(picked) > 0 and (h_norm >= tau_entropy or mandatory), "mandatory": mandatory, "entropy_norm": round(h_norm, 4), "selected": picked}


def select_plan_epc_aw(agent_plan_evals: Dict[str, Sequence[float]], planner_id: str) -> Tuple[int, int, bool]:
    if len(agent_plan_evals) < 3 or planner_id not in agent_plan_evals:
        raise ValueError("EPC-AW requires |A| >= 3 and planner_id")
    agents = list(agent_plan_evals.keys())
    n_plans = min(len(v) for v in agent_plan_evals.values())
    if n_plans <= 0:
        raise ValueError("Empty evaluations")
    ips: List[float] = []
    for k in range(n_plans):
        vals_k = [max(1e-12, float(agent_plan_evals[a][k])) for a in agents]
        mean_k = sum(vals_k) / float(len(agents))
        s_vals: List[float] = []
        for idx_a, e_i in enumerate(vals_k):
            oth = [v for j, v in enumerate(vals_k) if j != idx_a]
            e_bar = sum(oth) / float(max(1, len(oth)))
            s_vals.append(math.log(e_i) - math.log(max(1e-12, e_bar)))
        c_ips = sum(s_vals) / float(len(agents))
        ips.append(mean_k * math.exp(max(-4.0, min(2.0, c_ips))))
    idx_ips = max(range(n_plans), key=lambda k: ips[k])
    idx_pl = max(range(n_plans), key=lambda k: float(agent_plan_evals[planner_id][k]))
    return idx_ips, idx_pl, idx_ips != idx_pl


def _toks(text: str) -> List[str]:
    return [m.group(0).lower() for m in _TOK_RE.finditer(text or "")]


def _jaccard(a: Iterable[Any], b: Iterable[Any]) -> float:
    sa, sb = set(a), set(b)
    return 0.0 if (not sa and not sb) else float(len(sa & sb)) / float(max(1, len(sa | sb)))


class CampaignDAGController:
    def __init__(self, campaign_id: str, total_budget_tokens: int, b_max: int = 2, d_max: int = 2, tau_dup: float = 0.62, emergent_budget_frac: float = 0.20) -> None:
        self.campaign_id, self.total_budget_tokens = str(campaign_id), max(12000, int(total_budget_tokens))
        self.b_max, self.d_max, self.tau_dup = max(1, int(b_max)), max(0, int(d_max)), float(tau_dup)
        self.emergent_cap, self.emergent_used = int(self.total_budget_tokens * float(emergent_budget_frac)), 0
        self.legs: Dict[str, ResearchLeg] = {}
        self.backoff_until: Dict[str, float] = {}

    def add_root_leg(self, leg_id: str, objective: str, tokens_allocated: int = 12000) -> ResearchLeg:
        leg = ResearchLeg(leg_id, objective, 0, NodeState.PENDING, tokens_allocated=int(tokens_allocated))
        self.legs[leg_id] = leg
        return leg

    def _dup_sim(self, obj: str) -> float:
        tn = _toks(obj)
        gn = [tuple(tn[i : i + 3]) for i in range(max(0, len(tn) - 2))]
        best = 0.0
        for lg in self.legs.values():
            to = _toks(lg.objective)
            go = [tuple(to[i : i + 3]) for i in range(max(0, len(to) - 2))]
            best = max(best, 0.5 * _jaccard(gn, go) + 0.5 * _jaccard(tn, to))
        return best

    def spawn_emergent_leg(self, parent_id: str, leg_id: str, objective: str, requested_tokens: int = 12000, primary_sources: int = 0, kg_bridges: int = 0, has_primary_contradiction: bool = False) -> Tuple[bool, str, Optional[ResearchLeg]]:
        p = self.legs.get(parent_id)
        if p is None:
            return False, "PARENT_NOT_FOUND", None
        depth = p.depth + 1
        if depth > self.d_max:
            return False, "DEPTH_LIMIT_EXCEEDED", None
        if sum(1 for lg in self.legs.values() if lg.parent_id == parent_id) >= self.b_max:
            return False, "BRANCH_LIMIT_EXCEEDED", None
        if not ((primary_sources >= 2 and kg_bridges >= 2) or has_primary_contradiction):
            return False, "LOW_CAUSAL_SALIENCE", None
        if self._dup_sim(objective) >= self.tau_dup:
            return False, "DUPLICATE_OBJECTIVE", None
        req = max(1, int(requested_tokens))
        if self.emergent_used + req > self.emergent_cap:
            return False, "EMERGENT_BUDGET_EXHAUSTED", None
        lg = ResearchLeg(leg_id, objective, depth, NodeState.PENDING, parent_id=parent_id, tokens_allocated=req)
        self.legs[leg_id] = lg
        self.emergent_used += req
        return True, "SPAWNED", lg

    def acquire_lease(self, leg_id: str, worker_id: str, ttl_sec: float = 60.0, now_epoch: Optional[float] = None) -> bool:
        lg = self.legs.get(leg_id)
        now = time.time() if now_epoch is None else float(now_epoch)
        if lg is None or lg.state in (NodeState.COMPLETED, NodeState.PRUNED) or (lg.state == NodeState.RUNNING and lg.lease_expires_at > now):
            return False
        lg.state, lg.worker_id, lg.lease_expires_at = NodeState.RUNNING, str(worker_id), now + max(1.0, float(ttl_sec))
        return True

    def reclaim_expired_leases(self, now_epoch: Optional[float] = None) -> List[str]:
        now = time.time() if now_epoch is None else float(now_epoch)
        out: List[str] = []
        for lid, lg in self.legs.items():
            if lg.state == NodeState.RUNNING and lg.lease_expires_at <= now:
                lg.state, lg.worker_id = NodeState.LEASE_EXPIRED, None
                out.append(lid)
        return out

    def record_http_429(self, domain_key: str, attempt: int = 0, base_delay: float = 1.0, max_delay: float = 60.0, now_epoch: Optional[float] = None) -> float:
        now = time.time() if now_epoch is None else float(now_epoch)
        d = min(float(max_delay), float(base_delay) * (2.0 ** min(10, max(0, int(attempt)))))
        self.backoff_until[str(domain_key)] = now + d
        return d


@dataclass
class RingObservation:
    ring: int
    n_eff: float
    delta_n_eff: float
    f1: int
    f2: int
    observed_species: int
    total_mentions: int
    tokens_spent: int = 12000
    new_entities: float = 0.0
    contradictions: float = 0.0
    density_gain: float = 0.0
    max_tokens: int = 48000
    prev_total_mass: Optional[float] = None


@dataclass
class SaturationVerdict:
    saturated: bool
    reason: str
    delta_i: float
    chao1: float
    chao1_var: float
    recall_low95: float
    gt_cov: float
    voi_headroom: float
    net_gain: float
    floor_passed: bool


def compute_delta_i(obs: RingObservation) -> float:
    if float(obs.delta_n_eff) <= 0.0:
        return 0.0
    num = float(obs.delta_n_eff) + 2.5 * float(obs.contradictions) + 3.0 * float(obs.new_entities) + 0.5 * float(obs.density_gain)
    mass = float(obs.prev_total_mass) if obs.prev_total_mass is not None else float(obs.n_eff)
    return round(num / max(1.0, mass), 6)


def evaluate_saturation(obs: RingObservation, prev_delta_i: float, floor_passed: bool, min_rings: int = 2, max_rings: int = 5, eps_delta_i: float = 0.06, target_recall_low: float = 0.85, target_gt_cov: float = 0.88, lambda_cost: float = 0.40) -> SaturationVerdict:
    f1, f2, s_obs, n = max(0.0, float(obs.f1)), max(0.0, float(obs.f2)), max(1.0, float(obs.observed_species)), max(1.0, float(obs.total_mentions))
    chao1 = s_obs + (f1 * max(0.0, f1 - 1.0)) / (2.0 * (f2 + 1.0))
    var = (f2 * (0.5 * ((f1 / f2) ** 2) + ((f1 / f2) ** 3) + 0.25 * ((f1 / f2) ** 4))) if f2 > 0.0 else (0.5 * f1 * max(0.0, f1 - 1.0) + 0.25 * f1 * (max(0.0, 2.0 * f1 - 1.0) ** 2))
    r_low = min(1.0, s_obs / max(1.0, chao1 + 1.96 * math.sqrt(max(0.0, var))))
    gt_denom = max(1e-9, (n - 1.0) * f1 + 2.0 * f2)
    gt = max(0.0, min(1.0, 1.0 - (f1 / max(1.0, n)) * (((n - 1.0) * f1) / gt_denom)))
    voi = max(0.0, 1.0 - r_low * gt)
    net = voi - float(lambda_cost) * min(1.0, float(obs.tokens_spent) / max(1.0, float(obs.max_tokens)))
    di = compute_delta_i(obs)
    sat, rsn = False, "CONTINUE_EXCAVATION"
    if obs.ring >= max_rings:
        sat, rsn = True, "MAX_RINGS_REACHED"
    elif obs.ring >= min_rings and floor_passed:
        if di <= eps_delta_i and float(prev_delta_i) <= eps_delta_i and r_low >= target_recall_low and gt >= target_gt_cov:
            sat, rsn = True, "EPISTEMIC_SATURATION"
        elif net <= 0.0:
            sat, rsn = True, "VOI_DIMINISHING_RETURNS"
    return SaturationVerdict(sat, rsn, di, round(chao1, 4), round(var, 4), round(r_low, 4), round(gt, 4), round(voi, 4), round(net, 4), bool(floor_passed))


@dataclass
class PerLegFloorMetrics:
    n_eff: float
    primary_ratio: float
    contradiction_checked: float
    tokens_spent: int
    entity_coverage: float
    evidence_density: float
    ghost_citations: int = 0
    shallow_paragraphs: int = 0


@dataclass
class FloorThresholds:
    min_n_eff: float = 2.0
    min_primary_ratio: float = 0.40
    min_contradiction_checked: float = 1.0
    min_tokens_spent: int = 12000
    min_entity_coverage: float = 0.70
    min_evidence_density: float = 0.50


@dataclass
class ReexcavationTicket:
    failed_axes: List[str]
    targeted_query: str
    reason: str


def check_hard_floor(metrics: PerLegFloorMetrics, thresholds: Optional[FloorThresholds] = None, objective: str = "") -> Tuple[bool, List[str], Optional[ReexcavationTicket]]:
    th = thresholds or FloorThresholds()
    checks = [
        ("n_eff", metrics.n_eff < th.min_n_eff), ("primary_ratio", metrics.primary_ratio < th.min_primary_ratio),
        ("contradiction_checked", metrics.contradiction_checked < th.min_contradiction_checked), ("tokens_spent", metrics.tokens_spent < th.min_tokens_spent),
        ("entity_coverage", metrics.entity_coverage < th.min_entity_coverage), ("evidence_density", metrics.evidence_density < th.min_evidence_density),
        ("ghost_citations", metrics.ghost_citations > 0), ("shallow_paragraphs", metrics.shallow_paragraphs > 0),
    ]
    fails = [k for k, bad in checks if bad]
    return (False, fails, ReexcavationTicket(fails, f"{objective or 'research'} verify: {','.join(fails[:3])}", "HARD_FLOOR_FAILED")) if fails else (True, [], None)


def run_depth_inquisitor(leg_objective: str, worker_provider: str, inquisitor_provider: str, metrics: PerLegFloorMetrics, sampled_claims_with_spans: Sequence[Dict[str, Any]], cold_probe_fn: Callable[[Dict[str, Any]], Dict[str, Any]]) -> Dict[str, Any]:
    if str(worker_provider).strip().lower() == str(inquisitor_provider).strip().lower():
        raise ValueError("CROSS_PROVIDER_REQUIRED")
    pkt = {"objective": str(leg_objective), "claims": list(sampled_claims_with_spans[:15]), "adversarial_probes": [{"probe_id": f"p{i}", "prompt": str(c.get("claim", ""))[:80]} for i, c in enumerate(sampled_claims_with_spans[:5])]}
    res = cold_probe_fn(pkt)
    ok_floor, fails, _ = check_hard_floor(metrics, objective=leg_objective)
    return {"passed": bool(ok_floor and res.get("ok", True)), "failed_axes": fails, "counter_witness": str(res.get("counter_witness") or f"counter {leg_objective[:40]}"), "targeted_query": str(res.get("targeted_query") or f"verify {leg_objective[:40]}"), "cold_claims_audited": len(pkt["claims"])}


@dataclass
class SourceDocument:
    doc_id: str
    url: str
    text: str
    domain: str = ""
    citations: Tuple[str, ...] = ()
    doi: str = ""
    commit_sha: str = ""
    is_official_spec: bool = False
    has_tables_or_code: bool = False
    spoof_flag: bool = False


def classify_provenance_tier(doc: SourceDocument, seen_dois: Optional[Dict[str, int]] = None) -> int:
    toks = _toks(doc.text)
    if doc.spoof_flag or len(toks) < 60:
        return 4
    td = float(len(_TECH_RE.findall(doc.text))) / float(max(1, len(toks)))
    if float(len(set(toks))) / float(len(toks)) < 0.25 and td < 0.01:
        return 4
    doi_m = bool(doc.doi and seen_dois is not None and seen_dois.get(doc.doi, 0) >= 2)
    if (doc.is_official_spec or doc.commit_sha or doi_m) and (doc.has_tables_or_code or td >= 0.02):
        return 1
    return 2 if (doc.has_tables_or_code or td >= 0.02 or len(doc.citations) >= 2) else 3


def compute_simhash64(text: str) -> int:
    v = [0] * 64
    for tok in _toks(text):
        h = int.from_bytes(hashlib.blake2b(tok.encode("utf-8"), digest_size=8).digest(), "big")
        for b in range(64):
            v[b] += 1 if ((h >> b) & 1) else -1
    out = 0
    for b in range(64):
        if v[b] > 0:
            out |= (1 << b)
    return out


def compute_minhash(text: str, num_perm: int = 64) -> Tuple[int, ...]:
    toks = _toks(text)
    shingles = {" ".join(toks[i : i + 3]) for i in range(max(1, len(toks) - 2))}
    return tuple(min((int.from_bytes(hashlib.blake2b(i.to_bytes(2, "big") + sh.encode("utf-8"), digest_size=8).digest(), "big") for sh in shingles), default=(1 << 64) - 1) for i in range(num_perm))


def minhash_jaccard(sig_a: Sequence[int], sig_b: Sequence[int]) -> float:
    n = min(len(sig_a), len(sig_b))
    return 0.0 if n <= 0 else float(sum(1 for i in range(n) if sig_a[i] == sig_b[i])) / float(n)


def compute_effective_independent_sources(docs: Sequence[SourceDocument], sim_matrix: Optional[Dict[Tuple[int, int], float]] = None) -> float:
    if not docs:
        return 0.0
    dois: Dict[str, int] = {}
    for d in docs:
        if d.doi:
            dois[d.doi] = dois.get(d.doi, 0) + 1
    ws = [TIER_WEIGHT.get(classify_provenance_tier(d, dois), 0.0) for d in docs]
    sh, mh = [compute_simhash64(d.text) for d in docs], [compute_minhash(d.text) for d in docs]
    by_id, par = {d.doc_id: i for i, d in enumerate(docs)}, list(range(len(docs)))

    def _find(x: int) -> int:
        for _ in range(len(docs) + 1):
            if par[x] == x:
                return x
            par[x] = par[par[x]]
            x = par[x]
        return x

    def _union(a: int, b: int) -> None:
        ra, rb = _find(a), _find(b)
        if ra != rb:
            par[max(ra, rb)] = min(ra, rb)

    for i, d in enumerate(docs):
        for cid in d.citations:
            if cid in by_id:
                _union(i, by_id[cid])
        for j in range(i + 1, len(docs)):
            if (sh[i] ^ sh[j]).bit_count() <= 3 or minhash_jaccard(mh[i], mh[j]) >= 0.45:
                _union(i, j)

    cmax: Dict[int, float] = {}
    for i, w in enumerate(ws):
        r = _find(i)
        cmax[r] = max(cmax.get(r, 0.0), w)
    n_dong = 0.0
    for i, w in enumerate(ws):
        prod = 1.0
        for j in range(i):
            c_ij = float(sim_matrix.get((i, j), sim_matrix.get((j, i), minhash_jaccard(mh[i], mh[j])))) if sim_matrix else (1.0 if _find(i) == _find(j) else minhash_jaccard(mh[i], mh[j]))
            prod *= max(0.0, min(1.0, 1.0 - c_ij))
        n_dong += w * prod
    return round(min(sum(cmax.values()), n_dong), 4)


class AcquisitionAction(str, Enum):
    REUSE_EXISTING = "reuse_existing"
    FORGE_NEW = "forge_new"
    COMPOSE_EXISTING = "compose_existing"
    REJECT_UNSAFE = "reject_unsafe"


@dataclass
class CapabilityGap:
    gap_id: str
    domain: str
    description: str


@dataclass
class LocalToolMatch:
    tool_id: str
    s_domain: float
    s_tool: float


def mcp_zero_score(s_domain: float, s_tool: float) -> float:
    sd, st = max(0.0, min(1.0, float(s_domain))), max(0.0, min(1.0, float(s_tool)))
    return round((sd * st) * max(sd, st), 6)


def decide_capability_strategy(gap: CapabilityGap, matches: Sequence[LocalToolMatch], min_reuse_score: float = 0.55) -> Tuple[AcquisitionAction, Optional[str], float]:
    _ = gap
    best_id, best_sc = None, 0.0
    for m in matches:
        sc = mcp_zero_score(m.s_domain, m.s_tool)
        if sc > best_sc:
            best_sc, best_id = sc, m.tool_id
    return (AcquisitionAction.REUSE_EXISTING, best_id, best_sc) if (best_id and best_sc >= min_reuse_score) else (AcquisitionAction.FORGE_NEW, None, best_sc)


def check_forged_code_ast_invariants(code_str: str) -> Tuple[bool, List[str]]:
    errs: List[str] = []
    try:
        tree = ast.parse(code_str)
    except SyntaxError as exc:
        return False, [f"SYNTAX_ERROR:{exc}"]
    for nd in ast.walk(tree):
        if isinstance(nd, ast.Import):
            errs.extend(f"FORBIDDEN_IMPORT:{a.name}" for a in nd.names if a.name.split(".")[0] in _FORGE_BAD_MODS)
        elif isinstance(nd, ast.ImportFrom) and nd.module and nd.module.split(".")[0] in _FORGE_BAD_MODS:
            errs.append(f"FORBIDDEN_IMPORT:{nd.module}")
        elif isinstance(nd, ast.Call) and isinstance(nd.func, ast.Name) and nd.func.id in _FORGE_BAD_CALLS:
            errs.append(f"FORBIDDEN_CALL:{nd.func.id}")
        elif isinstance(nd, ast.ExceptHandler) and (nd.type is None or (len(nd.body) == 1 and isinstance(nd.body[0], (ast.Pass, ast.Continue)))):
            errs.append("FORBIDDEN_SILENT_EXCEPT")
    return len(errs) == 0, errs


def generate_ast_mutants(code_str: str, max_mutants: int = 8) -> List[str]:
    tree = ast.parse(code_str)
    mutants: List[str] = []
    targets = [(i, "cmp" if isinstance(n, ast.Compare) else "bin" if isinstance(n, ast.BinOp) else "bool") for i, n in enumerate(ast.walk(tree)) if (isinstance(n, ast.Compare) and n.ops) or (isinstance(n, ast.BinOp) and isinstance(n.op, (ast.Add, ast.Sub, ast.Mult))) or (isinstance(n, ast.Constant) and isinstance(n.value, bool))]
    swap = {ast.Lt: ast.GtE(), ast.LtE: ast.Gt(), ast.Gt: ast.LtE(), ast.GtE: ast.Lt(), ast.Eq: ast.NotEq(), ast.NotEq: ast.Eq()}
    for t_idx, kind in targets[:max_mutants]:
        clone = ast.parse(code_str)
        nodes = list(ast.walk(clone))
        if t_idx >= len(nodes):
            continue
        nd = nodes[t_idx]
        if kind == "cmp" and isinstance(nd, ast.Compare) and nd.ops:
            nd.ops[0] = swap.get(type(nd.ops[0]), ast.NotEq())
        elif kind == "bin" and isinstance(nd, ast.BinOp):
            nd.op = ast.Sub() if isinstance(nd.op, ast.Add) else ast.Add()
        elif kind == "bool" and isinstance(nd, ast.Constant) and isinstance(nd.value, bool):
            nd.value = not nd.value
        mutants.append(ast.unparse(clone))
    return mutants


def evaluate_graduation_gate(code_str: str, kill_rate: float, mutants_total: int, skillspector_crit_high: int, tasks_passed: int, tfidf_similarity: float, max_loc: int = 250) -> Tuple[bool, List[str]]:
    ast_ok, reasons = check_forged_code_ast_invariants(code_str)
    if mutants_total < 4 or kill_rate < 0.70:
        reasons.append("MUTATION_SCORE_LOW")
    if skillspector_crit_high > 0:
        reasons.append("SKILLSPECTOR_FINDINGS")
    if tasks_passed < 2:
        reasons.append("INSUFFICIENT_TASK_PROOFS")
    if tfidf_similarity >= 0.55:
        reasons.append("HIGH_TFIDF_REDUNDANCY")
    if len(code_str.splitlines()) > max_loc:
        reasons.append("EXCEEDS_MAX_LOC")
    return ast_ok and len(reasons) == 0, reasons


def verify_mcp_manifest_pin(server_id: str, current_manifest: Dict[str, Any], pinned_sha256: str) -> Dict[str, Any]:
    cur = hashlib.sha256(json.dumps(current_manifest, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    ok = cur == str(pinned_sha256 or "").strip().lower()
    return {"ok": ok, "server_id": server_id, "status": "MATCH" if ok else "RUG_PULL_DETECTED", "current_sha256": cur, "pinned_sha256": pinned_sha256}


class TrustLevel(IntEnum):
    UNTRUSTED = 0
    EXTERNAL = 1
    DERIVED = 2
    VERIFIED = 3
    SYSTEM = 4


@dataclass
class TaintedValue:
    value: Any
    trust: TrustLevel
    capabilities: Tuple[str, ...] = ()
    sources: Tuple[str, ...] = ()

    def derive(self, new_value: Any, parents: Sequence["TaintedValue"] = (), requested_trust: Optional[TrustLevel] = None) -> "TaintedValue":
        min_t = min([int(self.trust), *[int(p.trust) for p in parents]])
        if requested_trust is not None and int(requested_trust) > min_t:
            raise PermissionError("DENIED_ASI06_NON_AMPLIFICATION")
        caps = set(self.capabilities)
        for p in parents:
            caps &= set(p.capabilities)
        srcs = tuple(dict.fromkeys([*self.sources, *[s for p in parents for s in p.sources]]))
        return TaintedValue(new_value, TrustLevel(min_t), tuple(sorted(caps)), srcs)


def enforce_camel_tool_policy(tool_name: str, args: Dict[str, TaintedValue], is_sink_egress: bool = False) -> Tuple[bool, str]:
    for v in args.values():
        if v.trust <= TrustLevel.EXTERNAL and is_sink_egress:
            return False, "DENIED_CAMEL_EXFILTRATION"
        if "no_exec" in v.capabilities and "shell" in tool_name.lower():
            return False, "DENIED_ASI06_NON_AMPLIFICATION"
    return True, "ALLOWED"


@dataclass
class BitemporalClaimNode:
    node_id: str
    claim: str
    valid_from: str
    valid_until: Optional[str] = None
    parents: Tuple[str, ...] = ()
    independent_sources: int = 1
    version: int = 1
    stratum: int = 1
    voi_drift: float = 0.0
    revoked: bool = False
    source_sha256s: Tuple[str, ...] = ()

    @property
    def derived_from(self) -> Tuple[str, ...]:
        return self.parents


class BitemporalTetherMemory:
    def __init__(self) -> None:
        self._nodes: Dict[str, BitemporalClaimNode] = {}
        self.revoked_sources: set[str] = set()
        self.revoked_node_ids: set[str] = set()

    def commit_node(self, node: BitemporalClaimNode, expected_ancestor_epochs: Optional[Dict[str, int]] = None, expected_version: Optional[int] = None) -> bool:
        if any(str(s) in self.revoked_sources for s in getattr(node, "source_sha256s", ())):
            return False
        queue, visited = list(node.parents), set()
        for _ in range(len(self._nodes) + len(queue) + 2):
            if not queue:
                break
            pid = str(queue.pop(0))
            if pid in visited:
                continue
            visited.add(pid)
            if pid in self.revoked_sources or pid in self.revoked_node_ids:
                return False
            anc = self._nodes.get(pid)
            if anc is not None:
                if anc.revoked or anc.valid_until is not None:
                    return False
                if expected_ancestor_epochs is not None and pid in expected_ancestor_epochs and int(anc.version) != int(expected_ancestor_epochs[pid]):
                    return False
                queue.extend(p2 for p2 in anc.parents if p2 not in visited)
        cur = self._nodes.get(node.node_id)
        if expected_version is not None and cur is not None and cur.version != int(expected_version):
            return False
        if cur is not None:
            node.version = cur.version + 1
        self._nodes[node.node_id] = node
        return True

    def read_with_tether_check(self, node_id: str, max_hops: int = 3) -> Tuple[bool, Optional[BitemporalClaimNode], List[str]]:
        root = self._nodes.get(node_id)
        if root is None or root.revoked:
            return False, root, [node_id]
        front, seen, bad = list(root.parents), {node_id}, []
        for _ in range(max(1, int(max_hops))):
            nxt: List[str] = []
            for pid in front:
                if pid in seen:
                    continue
                seen.add(pid)
                p = self._nodes.get(pid)
                if p is None or p.revoked:
                    bad.append(pid)
                else:
                    nxt.extend(p.parents)
            front = nxt
            if not front:
                break
        return len(bad) == 0, root, bad

    def provenance_cascading_rollback(self, tainted_root_id: str) -> List[str]:
        self.revoked_node_ids.add(tainted_root_id)
        root = self._nodes.get(tainted_root_id)
        if root is None:
            return []
        root.revoked = True
        self.revoked_sources.update(str(s) for s in getattr(root, "source_sha256s", ()))
        revoked = [root.node_id]
        for _ in range(len(self._nodes) + 1):
            chg = False
            for nid, nd in self._nodes.items():
                if not nd.revoked and nd.parents and sum(1 for pid in nd.parents if pid in self._nodes and not self._nodes[pid].revoked) == 0 and nd.independent_sources < 2:
                    nd.revoked, chg = True, True
                    self.revoked_node_ids.add(nid)
                    self.revoked_sources.update(str(s) for s in getattr(nd, "source_sha256s", ()))
                    revoked.append(nid)
            if not chg:
                break
        return revoked

    def select_errand_revalidations(self, max_items: int = 10, deadband: float = 0.08) -> List[str]:
        cands = [n for n in self._nodes.values() if not n.revoked and abs(float(n.voi_drift)) > float(deadband)]
        cands.sort(key=lambda n: (-int(n.stratum), -abs(float(n.voi_drift))))
        return [n.node_id for n in cands[: max(1, int(max_items))]]


def finalize_sqlite_for_readonly(db_path: str) -> Dict[str, Any]:
    abs_p = os.path.abspath(db_path)
    con = sqlite3.connect(abs_p, timeout=5.0)
    try:
        con.execute("PRAGMA wal_checkpoint(TRUNCATE);")
        con.execute("PRAGMA journal_mode = DELETE;")
        con.commit()
    finally:
        con.close()
    ro = sqlite3.connect(Path(abs_p).resolve().as_uri() + "?immutable=1", uri=True, timeout=2.0)
    try:
        jm = str(ro.execute("PRAGMA journal_mode;").fetchone()[0]).lower()
    finally:
        ro.close()
    return {"db_path": abs_p, "journal_mode": jm, "immutable_verified": True}


_STD_DISTUTILS_PTH = "import os; var = 'SETUPTOOLS_USE_DISTUTILS'; enabled = os.environ.get(var, 'local') == 'local'; enabled and __import__('_distutils_hack').add_shim()"


def _is_suspect_pth_content(text: str) -> bool:
    kept = [
        st for st in (ln.strip() for ln in text.splitlines())
        if st and not st.startswith("#")
        and st.rstrip("; ") not in ("import _distutils_hack; _distutils_hack.add_shim()", _STD_DISTUTILS_PTH)
        and not _EDITABLE_PTH_LINE_RE.fullmatch(st.rstrip("; "))
    ]
    return bool(_PTH_SUSPECT_RE.search("\n".join(kept))) if kept else False


def check_supply_chain_hygiene(extra_site_dirs: Sequence[str] = (), extra_pth_dirs: Optional[Sequence[str]] = None) -> Dict[str, Any]:
    bad_m = [m for m in ("litellm", "posthog") if m in sys.modules]
    manual = list(extra_site_dirs) + list(extra_pth_dirs or ())
    sps = manual if manual else [p for p in site.getsitepackages() if os.path.isdir(p)]
    sus_pth, bad_d = [], []
    for sp in sps:
        spp = Path(sp)
        if not spp.is_dir():
            continue
        for pth in spp.glob("*.pth"):
            nm = pth.name.lower()
            if "litellm" in nm or "posthog" in nm or _is_suspect_pth_content(pth.read_text(encoding="utf-8", errors="ignore")):
                sus_pth.append(str(pth))
        for pkg in ("litellm", "posthog"):
            if (spp / pkg).exists() or any(spp.glob(f"{pkg}*.dist-info")):
                bad_d.append(f"{sp}:{pkg}")
    return {"clean": (not bad_m and not sus_pth and not bad_d), "loaded_forbidden": bad_m, "suspect_pth_files": sus_pth, "suspicious_pth": sus_pth, "forbidden_dists": bad_d}


def _slugify_id(raw: str, max_len: int = 48) -> str:
    val = re.sub(r"[^a-z0-9_-]+", "_", str(raw or "").lower()).strip("_-")
    return (val[:max_len].strip("_-")) or "topic"


class MultiSourcePrimaryDiscoverer:
    """Buscador multi-fuente gratuito ($0 API keys): arXiv + GitHub + Wikipedia."""

    USER_AGENT = "ElAleph-Omniscient/33.0 (research; +https://github.com/Matyxw/Aleph)"

    def __init__(
        self,
        arxiv_endpoint: str = "https://export.arxiv.org/api/query",
        github_endpoint: str = "https://api.github.com/search/repositories",
        wikipedia_endpoint: str = "https://en.wikipedia.org/w/api.php",
        timeout_sec: float = 12.0,
        allow_local_for_test: bool = False,
    ) -> None:
        self.arxiv_endpoint = str(arxiv_endpoint).strip()
        self.github_endpoint = str(github_endpoint).strip()
        self.wikipedia_endpoint = str(wikipedia_endpoint).strip()
        self.timeout_sec = max(1.0, float(timeout_sec))
        self.allow_local_for_test = bool(allow_local_for_test)

    def _http_get(self, url: str, headers: Optional[Dict[str, str]] = None) -> str:
        from aleph_core.security.supply_chain_and_reach import _is_safe_public_url

        if not _is_safe_public_url(url, allow_local_for_test=self.allow_local_for_test):
            raise PermissionError(f"SSRF_BLOCKED: {url}")
        hdrs = {"User-Agent": self.USER_AGENT, "Accept": "application/json, application/atom+xml, text/xml;q=0.9"}
        if headers:
            hdrs.update(headers)
        req = urllib.request.Request(url, headers=hdrs)
        with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
            return resp.read(1_048_576).decode("utf-8", errors="replace")

    def discover_arxiv(self, query: str, max_results: int = 4) -> List[Dict[str, Any]]:
        q = urllib.parse.quote_plus(" ".join(str(query or "").split())[:180])
        sep = "&" if "?" in self.arxiv_endpoint else "?"
        url = f"{self.arxiv_endpoint}{sep}search_query=all:{q}&start=0&max_results={max(1, int(max_results))}&sortBy=relevance"
        try:
            xml_txt = self._http_get(url)
            root = ET.fromstring(xml_txt)
        except PermissionError:
            raise
        except Exception as exc:
            _LOG.debug("arXiv discovery degraded cleanly: %s", exc)
            return []
        out: List[Dict[str, Any]] = []
        for entry in root.iter():
            if not str(entry.tag).endswith("entry"):
                continue
            vals: Dict[str, str] = {}
            for ch in entry:
                tag = str(ch.tag).split("}", 1)[-1]
                if ch.text and tag in ("id", "title", "summary", "published"):
                    vals[tag] = " ".join(ch.text.split())
            link_u = vals.get("id", "")
            if not link_u:
                continue
            out.append({
                "url": link_u,
                "title": vals.get("title", link_u),
                "source_channel": "arxiv",
                "hint_tier": 1,
                "published_ts": vals.get("published", ""),
                "summary": vals.get("summary", ""),
            })
        return out[: max(1, int(max_results))]

    def discover_github(self, query: str, max_results: int = 4) -> List[Dict[str, Any]]:
        q = urllib.parse.quote_plus(" ".join(str(query or "").split())[:160])
        sep = "&" if "?" in self.github_endpoint else "?"
        url = f"{self.github_endpoint}{sep}q={q}&sort=stars&order=desc&per_page={max(1, int(max_results))}"
        hdrs: Dict[str, str] = {}
        tok = (os.environ.get("GITHUB_TOKEN") or "").strip()
        if tok:
            hdrs["Authorization"] = f"Bearer {tok}"
        try:
            data = json.loads(self._http_get(url, headers=hdrs))
        except PermissionError:
            raise
        except Exception as exc:
            _LOG.debug("GitHub discovery degraded cleanly: %s", exc)
            return []
        items = data.get("items") if isinstance(data, dict) else []
        out: List[Dict[str, Any]] = []
        for it in (items if isinstance(items, list) else []):
            if not isinstance(it, dict) or not it.get("html_url"):
                continue
            stars = int(it.get("stargazers_count") or 0)
            out.append({
                "url": str(it["html_url"]),
                "title": str(it.get("full_name") or it["html_url"]),
                "source_channel": "github",
                "hint_tier": 1 if stars >= 500 else 2,
                "published_ts": str(it.get("updated_at") or ""),
                "summary": f"Stars={stars}. " + str(it.get("description") or ""),
            })
        return out[: max(1, int(max_results))]

    def discover_wikipedia(self, query: str, max_results: int = 3) -> List[Dict[str, Any]]:
        q = urllib.parse.quote_plus(" ".join(str(query or "").split())[:140])
        sep = "&" if "?" in self.wikipedia_endpoint else "?"
        url = f"{self.wikipedia_endpoint}{sep}action=query&list=search&srsearch={q}&srlimit={max(1, int(max_results))}&format=json"
        try:
            data = json.loads(self._http_get(url))
        except PermissionError:
            raise
        except Exception as exc:
            _LOG.debug("Wikipedia discovery degraded cleanly: %s", exc)
            return []
        rows = ((data.get("query") or {}).get("search") or []) if isinstance(data, dict) else []
        out: List[Dict[str, Any]] = []
        for r in (rows if isinstance(rows, list) else []):
            if not isinstance(r, dict) or not r.get("title"):
                continue
            title = str(r["title"])
            page_u = str(r.get("url") or f"https://en.wikipedia.org/wiki/{urllib.parse.quote(title.replace(' ', '_'))}")
            snip = re.sub(r"<[^>]+>", "", str(r.get("snippet") or ""))
            out.append({
                "url": page_u,
                "title": title,
                "source_channel": "wikipedia",
                "hint_tier": 2,
                "published_ts": str(r.get("timestamp") or ""),
                "summary": " ".join(snip.split()),
            })
        return out[: max(1, int(max_results))]

    def discover_all(self, query: str, max_per_channel: int = 3, seen_urls: Optional[Iterable[str]] = None) -> List[Dict[str, Any]]:
        from aleph_core.security.supply_chain_and_reach import _is_safe_public_url

        seen = {str(u).strip().rstrip("/") for u in (seen_urls or ())}
        combined = [
            *self.discover_arxiv(query, max_results=max_per_channel),
            *self.discover_github(query, max_results=max_per_channel),
            *self.discover_wikipedia(query, max_results=max_per_channel),
        ]
        out: List[Dict[str, Any]] = []
        for item in combined:
            norm_u = str(item.get("url") or "").strip().rstrip("/")
            if not norm_u or norm_u in seen:
                continue
            if not _is_safe_public_url(norm_u, allow_local_for_test=self.allow_local_for_test):
                continue
            seen.add(norm_u)
            out.append(item)
        out.sort(key=lambda c: (int(c.get("hint_tier", 2)), str(c.get("source_channel", ""))))
        return out


class OmniscientCampaignRunner:
    def __init__(self, repo_root: str, packs_root: Optional[str] = None) -> None:
        self.repo_root = os.path.abspath(repo_root)
        self.packs_root = os.path.abspath(packs_root) if packs_root else os.path.join(get_omniscient_dir(), "packs")

    def ingest_urls_to_pack(self, domain_slug: str, urls: Sequence[str], allow_local_for_test: bool = False, sync_wiki: bool = False) -> Dict[str, Any]:
        from aleph_core.security.supply_chain_and_reach import AgentReachBridge

        slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", str(domain_slug).strip()).strip("-") or "pack"
        pdir = os.path.join(self.packs_root, slug)
        rdir = os.path.join(pdir, "raw_sources")
        os.makedirs(rdir, exist_ok=True)
        docs, rows, sum_items = [], [], []
        for idx, u in enumerate(urls):
            md = str(AgentReachBridge.fetch_safe_intel(str(u), allow_local_for_test=allow_local_for_test).get("markdown") or "")
            sha = hashlib.sha256(md.encode("utf-8")).hexdigest()
            doc = SourceDocument(f"d{idx}_{sha[:8]}", str(u), md, has_tables_or_code=("```" in md or "|" in md))
            tier = classify_provenance_tier(doc)
            docs.append(doc)
            rows.append((doc.doc_id, str(u), tier, md))
            snip = " ".join(md.split())[:120]
            sum_items.append((idx + 1, doc.doc_id, tier, str(u), sha[:12], snip))
            Path(os.path.join(rdir, f"{sha}.json")).write_text(json.dumps({"url": str(u), "sha256": sha, "tier": tier, "markdown": md}, ensure_ascii=False), encoding="utf-8")
        n_eff = compute_effective_independent_sources(docs)
        dbp = os.path.join(pdir, "index.sqlite")
        con = sqlite3.connect(dbp, timeout=5.0)
        try:
            con.execute("CREATE VIRTUAL TABLE IF NOT EXISTS pack_fts USING fts5(doc_id UNINDEXED, url, tier UNINDEXED, body)")
            con.execute("DELETE FROM pack_fts")
            con.executemany("INSERT INTO pack_fts(doc_id, url, tier, body) VALUES (?, ?, ?, ?)", rows)
            con.commit()
        finally:
            con.close()
        ro_info = finalize_sqlite_for_readonly(dbp)
        Path(os.path.join(pdir, "claim_graph.jsonl")).write_text("\n".join(json.dumps({"doc_id": r[0], "url": r[1], "tier": r[2]}) for r in rows), encoding="utf-8")
        man = {"domain_slug": slug, "sources_count": len(docs), "n_eff": n_eff, "sqlite": ro_info, "updated_utc": datetime.now(timezone.utc).isoformat()}
        Path(os.path.join(pdir, "manifest.json")).write_text(json.dumps(man, indent=2, ensure_ascii=False), encoding="utf-8")
        wiki_synced, wiki_slug = False, ""
        if sync_wiki:
            from aleph_core.memory.llm_wiki import CompiledLLMWiki

            wiki_dir = os.path.join(pdir, "wiki")
            wiki = CompiledLLMWiki(wiki_dir)
            wiki.init_vault(wiki_dir)
            digest_path = os.path.join(pdir, f"{slug}_pack_summary.md")
            lines = [f"# Domain Pack: {slug}", "", f"- Sources: {len(docs)}", f"- N_eff: {n_eff}", ""]
            for num, did, tr, u_str, sh12, sn in sum_items:
                lines.append(f"{num}. `{did}` (Tier {tr}, sha256={sh12}): {u_str} — {sn}")
            Path(digest_path).write_text("\n".join(lines) + "\n", encoding="utf-8")
            wiki_res = wiki.ingest_source(
                source_path=digest_path,
                title=f"Domain Pack {slug}",
                summary=f"Compiled omniscient pack for {slug} ({len(docs)} sources, N_eff={n_eff}).",
                kind="concepts",
                tags=["omniscient", "domain-pack", slug],
            )
            wiki_synced, wiki_slug = True, str(wiki_res.get("slug", ""))
        return {"ok": True, "pack_dir": pdir, "db_path": dbp, "wiki_synced": wiki_synced, "wiki_slug": wiki_slug, **man}

    def run_research_campaign(
        self,
        topic: str,
        domain_slug: Optional[str] = None,
        subtopics: Optional[Sequence[str]] = None,
        max_rings: int = 3,
        max_urls_per_ring: int = 6,
        min_rings: int = 2,
        eps_delta_i: float = 0.06,
        sync_wiki: bool = True,
        resume: bool = True,
        allow_local_for_test: bool = False,
        discoverer: Optional[MultiSourcePrimaryDiscoverer] = None,
    ) -> Dict[str, Any]:
        from aleph_core.security.supply_chain_and_reach import AgentReachBridge, _neutralize_untrusted_text
        from aleph_core.state.event_log import redact_secrets_text

        slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", str(domain_slug or _slugify_id(topic, 48)).strip()).strip("_-") or "campaign"
        pdir = os.path.join(self.packs_root, slug)
        rdir, ddir = os.path.join(pdir, "raw_sources"), os.path.join(pdir, "dossiers")
        os.makedirs(rdir, exist_ok=True)
        os.makedirs(ddir, exist_ok=True)
        state_p = os.path.join(pdir, "campaign_state.json")

        if subtopics:
            legs = [(_slugify_id(st, 36), " ".join(str(st).split())) for st in list(subtopics)[:6] if str(st).strip()]
        else:
            legs = [
                ("fundamentals_mechanisms", f"{topic} theory mechanisms formal principles"),
                ("state_of_art_benchmarks", f"{topic} benchmark evaluation failure modes"),
                ("tools_implementations", f"{topic} open source implementation architecture"),
            ]
        if not legs:
            legs = [("core_domain", str(topic))]

        state: Dict[str, Any] = {"topic": topic, "domain_slug": slug, "completed_legs": [], "seen_urls": [], "docs_meta": [], "legs_info": {}}
        resumed = False
        if resume and os.path.isfile(state_p):
            try:
                loaded = json.loads(Path(state_p).read_text(encoding="utf-8"))
                if isinstance(loaded, dict) and loaded.get("domain_slug") == slug:
                    state.update(loaded)
                    resumed = True
            except Exception as exc:
                _LOG.debug("Campaign state reset cleanly: %s", exc)

        def _save_state() -> None:
            tmp = f"{state_p}.{os.getpid()}.tmp"
            Path(tmp).write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, state_p)

        disc = discoverer or MultiSourcePrimaryDiscoverer(allow_local_for_test=allow_local_for_test)
        seen_set = {str(u).strip().rstrip("/") for u in (state.get("seen_urls") or [])}
        per_ch = max(1, int(max_urls_per_ring) // 2)
        dossier_paths: List[str] = []

        for leg_slug, leg_obj in legs:
            dp = os.path.join(ddir, f"{leg_slug}.md")
            dossier_paths.append(dp)
            if leg_slug in (state.get("completed_legs") or []) and os.path.isfile(dp):
                continue
            leg_docs: List[SourceDocument] = []
            leg_entries: List[Dict[str, Any]] = []
            ring_hist: List[Dict[str, Any]] = []
            prev_n_eff, prev_delta_i, prev_mass = 0.0, 1.0, 1.0
            stop_reason = "MAX_RINGS_REACHED"

            for ring_idx in range(1, max(1, int(max_rings)) + 1):
                if ring_idx == 1:
                    rq = leg_obj
                elif ring_idx == 2:
                    rq = f"{leg_obj} counterexamples limitations pitfalls"
                else:
                    rq = f"{leg_obj} formal specification production postmortem 2025 2026"
                cands = disc.discover_all(rq, max_per_channel=per_ch, seen_urls=seen_set)[: max(1, int(max_urls_per_ring))]
                for cand in cands:
                    u = str(cand.get("url") or "").strip()
                    norm_u = u.rstrip("/")
                    if not norm_u or norm_u in seen_set:
                        continue
                    seen_set.add(norm_u)
                    raw_md = ""
                    try:
                        fetched = AgentReachBridge.fetch_safe_intel(u, timeout_sec=10.0, allow_local_for_test=allow_local_for_test)
                        raw_md = str(fetched.get("markdown") or "")
                    except Exception as exc:
                        _LOG.debug("Fetch fallback to channel abstract (%s): %s", u, exc)
                    title = str(cand.get("title") or u)
                    summ = str(cand.get("summary") or "")
                    if len(raw_md.split()) < 25 and summ:
                        raw_md = f"# {title}\n\n- Source: {u}\n- Channel: {cand.get('source_channel', 'web')}\n- Published: {cand.get('published_ts', '')}\n\n{summ}\n\n{raw_md}"
                    clean_md, flagged, _ = _neutralize_untrusted_text(redact_secrets_text(raw_md))
                    if not clean_md.strip():
                        continue
                    sha = hashlib.sha256(clean_md.encode("utf-8")).hexdigest()
                    hint_t = int(cand.get("hint_tier") or 2)
                    doc = SourceDocument(
                        f"{leg_slug}_{len(state['docs_meta'])}_{sha[:8]}",
                        u,
                        clean_md,
                        is_official_spec=(hint_t == 1),
                        has_tables_or_code=("```" in clean_md or "|" in clean_md or cand.get("source_channel") in ("arxiv", "github")),
                    )
                    tier = classify_provenance_tier(doc)
                    leg_docs.append(doc)
                    meta_e = {"doc_id": doc.doc_id, "leg": leg_slug, "url": u, "title": title, "channel": cand.get("source_channel", "web"), "tier": tier, "sha256": sha, "aegis_flagged": flagged, "snippet": " ".join(clean_md.split())[:160]}
                    leg_entries.append({**meta_e, "markdown": clean_md})
                    state["docs_meta"].append(meta_e)
                    Path(os.path.join(rdir, f"{sha}.json")).write_text(json.dumps({"url": u, "title": title, "sha256": sha, "tier": tier, "markdown": clean_md}, ensure_ascii=False), encoding="utf-8")

                n_eff_now = compute_effective_independent_sources(leg_docs)
                d_neff = max(0.0, n_eff_now - prev_n_eff)
                toks_pool = [t for d in leg_docs for t in _toks(d.text)[:120]]
                freq: Dict[str, int] = {}
                for tk in toks_pool:
                    freq[tk] = freq.get(tk, 0) + 1
                f1 = sum(1 for v in freq.values() if v == 1)
                f2 = sum(1 for v in freq.values() if v == 2)
                obs = RingObservation(
                    ring=ring_idx, n_eff=n_eff_now, delta_n_eff=d_neff, f1=f1, f2=f2,
                    observed_species=max(1, len(freq)), total_mentions=max(1, len(toks_pool)),
                    tokens_spent=max(12000, 12000 * ring_idx), new_entities=float(min(4, len(cands))),
                    prev_total_mass=max(1.0, prev_mass),
                )
                di = compute_delta_i(obs)
                verd = evaluate_saturation(obs, prev_delta_i=prev_delta_i, floor_passed=(n_eff_now >= 1.0), min_rings=min_rings, max_rings=max_rings, eps_delta_i=eps_delta_i)
                ring_hist.append({"ring": ring_idx, "query": rq, "sources": len(leg_docs), "n_eff": round(n_eff_now, 4), "delta_i": di, "saturated": verd.saturated, "reason": verd.reason})
                prev_n_eff, prev_delta_i, prev_mass = n_eff_now, di, max(1.0, prev_mass + d_neff + float(len(cands)))
                state["seen_urls"] = sorted(seen_set)
                _save_state()
                if verd.saturated:
                    stop_reason = verd.reason
                    break

            t_counts = {1: 0, 2: 0, 3: 0, 4: 0}
            for e in leg_entries:
                t_counts[int(e["tier"])] = t_counts.get(int(e["tier"]), 0) + 1
            d_lines = [
                f"# Dossier: {leg_slug}", "", f"- Objective: {leg_obj}",
                f"- Stop reason: {stop_reason} (rings={len(ring_hist)})",
                f"- N_eff: {round(prev_n_eff, 4)} | Tiers: {t_counts}", "", "## Sources & Full Extracted Knowledge", "",
            ]
            for e in leg_entries:
                d_lines.extend([f"### `{e['doc_id']}` (Tier {e['tier']}, {e['channel']}, sha256={e['sha256'][:12]})", f"URL: {e['url']}", "", str(e["markdown"])[:4000], ""])
            Path(dp).write_text("\n".join(d_lines), encoding="utf-8")
            state["completed_legs"].append(leg_slug)
            state["legs_info"][leg_slug] = {"objective": leg_obj, "sources": len(leg_entries), "n_eff": round(prev_n_eff, 4), "tier1_count": t_counts[1], "stop_reason": stop_reason, "rings": ring_hist}
            _save_state()

        # Reconstruye pack unificado desde todas las fuentes y dossiers acumulados
        all_docs: List[SourceDocument] = []
        fts_rows: List[Tuple[str, str, int, str]] = []
        leg_terms: Dict[str, set] = {}
        for me in (state.get("docs_meta") or []):
            r_path = os.path.join(rdir, f"{me['sha256']}.json")
            if not os.path.isfile(r_path):
                continue
            rdata = json.loads(Path(r_path).read_text(encoding="utf-8"))
            txt = str(rdata.get("markdown") or "")
            all_docs.append(SourceDocument(str(me["doc_id"]), str(me["url"]), txt, is_official_spec=(int(me["tier"]) == 1), has_tables_or_code=("```" in txt or "|" in txt)))
            fts_rows.append((str(me["doc_id"]), str(me["url"]), int(me["tier"]), txt))
            leg_terms.setdefault(str(me["leg"]), set()).update(_toks(txt)[:60])
        for dp in dossier_paths:
            if os.path.isfile(dp):
                dtxt = Path(dp).read_text(encoding="utf-8")
                fts_rows.append((f"dossier_{Path(dp).stem}", dp, 1, dtxt))

        term_legs: Dict[str, int] = {}
        for ts in leg_terms.values():
            for t in ts:
                term_legs[t] = term_legs.get(t, 0) + 1
        bridges = sorted(t for t, cnt in term_legs.items() if cnt >= 2)[:12]
        m_lines = [f"# Synthesis Matrix: {topic}", "", f"- Bridge concepts: {', '.join(bridges)}", "", "| Leg | Sources | N_eff | Tier1 | Stop Reason |", "| --- | ---: | ---: | ---: | --- |"]
        for lslug, lobj in legs:
            li = state["legs_info"].get(lslug, {})
            m_lines.append(f"| {lslug} | {li.get('sources', 0)} | {li.get('n_eff', 0.0)} | {li.get('tier1_count', 0)} | {li.get('stop_reason', '')} |")
        mat_p = os.path.join(pdir, "synthesis_matrix.md")
        Path(mat_p).write_text("\n".join(m_lines) + "\n", encoding="utf-8")

        total_n_eff = compute_effective_independent_sources(all_docs)
        dbp = os.path.join(pdir, "index.sqlite")
        con = sqlite3.connect(dbp, timeout=5.0)
        try:
            con.execute("CREATE VIRTUAL TABLE IF NOT EXISTS pack_fts USING fts5(doc_id UNINDEXED, url, tier UNINDEXED, body)")
            con.execute("DELETE FROM pack_fts")
            if fts_rows:
                con.executemany("INSERT INTO pack_fts(doc_id, url, tier, body) VALUES (?, ?, ?, ?)", fts_rows)
            con.commit()
        finally:
            con.close()
        ro_info = finalize_sqlite_for_readonly(dbp)
        Path(os.path.join(pdir, "claim_graph.jsonl")).write_text("\n".join(json.dumps({"doc_id": me["doc_id"], "url": me["url"], "tier": me["tier"], "leg": me["leg"]}) for me in (state.get("docs_meta") or [])), encoding="utf-8")
        man = {"domain_slug": slug, "topic": topic, "sources_count": len(all_docs), "n_eff": total_n_eff, "legs_completed": list(state.get("completed_legs") or []), "sqlite": ro_info, "updated_utc": datetime.now(timezone.utc).isoformat()}
        Path(os.path.join(pdir, "manifest.json")).write_text(json.dumps(man, indent=2, ensure_ascii=False), encoding="utf-8")

        wiki_synced, wiki_slug = False, ""
        if sync_wiki:
            from aleph_core.memory.llm_wiki import CompiledLLMWiki

            wiki = CompiledLLMWiki(os.path.join(pdir, "wiki"))
            wiki.init_vault(os.path.join(pdir, "wiki"))
            w_res = wiki.ingest_source(
                source_path=mat_p,
                title=f"Domain Pack {slug}",
                summary=f"Omniscient autopilot pack for {topic} ({len(all_docs)} sources, N_eff={total_n_eff}).",
                kind="concepts",
                tags=["omniscient", "domain-pack", slug],
            )
            wiki_synced, wiki_slug = True, str(w_res.get("slug", ""))

        return {
            "ok": True,
            "domain_slug": slug,
            "topic": topic,
            "pack_dir": pdir,
            "db_path": dbp,
            "legs_completed": list(state.get("completed_legs") or []),
            "total_sources": len(all_docs),
            "total_n_eff": total_n_eff,
            "dossiers": [p for p in dossier_paths if os.path.isfile(p)],
            "synthesis_matrix_path": mat_p,
            "wiki_synced": wiki_synced,
            "wiki_slug": wiki_slug,
            "sqlite": ro_info,
            "resumed": resumed,
        }

    def query_domain_pack(self, domain_slug: str, query: str, limit: int = 5) -> List[Dict[str, Any]]:
        slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", str(domain_slug).strip()).strip("-") or "pack"
        dbp = os.path.join(self.packs_root, slug, "index.sqlite")
        toks = _toks(query)[:8]
        if not os.path.isfile(dbp) or not toks:
            return []
        expr = " OR ".join(f'"{t}"' for t in toks)
        con = sqlite3.connect(Path(dbp).resolve().as_uri() + "?immutable=1", uri=True, timeout=2.0)
        try:
            rows = con.execute("SELECT doc_id, url, tier, substr(body, 1, 240), bm25(pack_fts) FROM pack_fts WHERE pack_fts MATCH ? ORDER BY bm25(pack_fts) ASC LIMIT ?", (expr, max(1, min(50, int(limit))))).fetchall()
            return [{"doc_id": r[0], "url": r[1], "tier": int(r[2]), "snippet": r[3], "bm25": round(float(r[4]), 4)} for r in rows]
        except sqlite3.Error as exc:
            _LOG.debug("Pack query skipped: %s", exc)
            return []
        finally:
            con.close()
