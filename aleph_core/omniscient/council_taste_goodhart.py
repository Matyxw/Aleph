"""El Aleph R21B: CrossFamilyCouncil, MetaResearcherEvolver (Pass^3/Shapley), SovereignTaste, DesignTranslator & GoodhartDriftDetector."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import logging
import math
import os
from pathlib import Path
import re
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

from aleph_core.omniscient import get_omniscient_dir
from aleph_core.security.immutable_boundary import compute_boundary_manifest

_LOG = logging.getLogger(__name__)
_THINK_RE = re.compile(r"<(?:think|scratchpad)>.*?</(?:think|scratchpad)>", re.I | re.DOTALL)
_COT_LINE_RE = re.compile(r"(?im)^(?:chain\s+of\s+thought|internal\s+reasoning)\s*:.*$")
_URL_RE = re.compile(r"https?://[^\s\"'<>)]+")
_MODEL_RE = re.compile(r"\b(?:gpt-[345o][-\w.]*|claude-[-\w.]+|gemini-[-\w.]+|llama[-\w.]+|deepseek[-\w.]+|qwen[-\w.]+|mistral[-\w.]+)\b", re.I)


@dataclass
class SanitizedTracePacket:
    sanitized_text: str
    redactions_count: int
    stripped_urls: List[str] = field(default_factory=list)

    @classmethod
    def from_raw(cls, raw_trace: str, verified_urls: Sequence[str] = (), forbidden_names: Sequence[str] = ()) -> "SanitizedTracePacket":
        txt = str(raw_trace or "")
        redactions = 0
        for pat in (_THINK_RE, _COT_LINE_RE):
            txt, n = pat.subn("[REDACTED_REASONING]", txt)
            redactions += n
        txt, nm_n = _MODEL_RE.subn("[REDACTED_MODEL]", txt)
        redactions += nm_n
        for fname in forbidden_names:
            fn = str(fname or "").strip()
            if fn:
                txt, c_n = re.subn(re.escape(fn), "[REDACTED_MODEL]", txt, flags=re.I)
                redactions += c_n
        vset = {str(u).strip() for u in verified_urls if str(u).strip()}
        stripped: List[str] = []

        def _url_sub(m: re.Match[str]) -> str:
            u = m.group(0)
            if u in vset:
                return u
            stripped.append(u)
            return "[UNVERIFIED_URL_STRIPPED]"

        txt = _URL_RE.sub(_url_sub, txt)
        redactions += len(stripped)
        return cls(txt, redactions, stripped)


def select_orthogonal_panel(candidates: Sequence[Dict[str, Any]], generator_family: str, m: int = 3) -> List[Dict[str, Any]]:
    gen_fam = str(generator_family or "").strip().lower()
    picked: List[Dict[str, Any]] = []
    seen_fams: set[str] = {gen_fam} if gen_fam else set()
    seen_lineages: set[str] = set()
    for c in candidates:
        fam = str(c.get("family") or "").strip().lower()
        lin = str(c.get("lineage_id") or c.get("distilled_from") or fam).strip().lower()
        if not fam or fam == gen_fam or lin == gen_fam or fam in seen_fams or (lin and lin in seen_lineages):
            continue
        seen_fams.add(fam)
        if lin:
            seen_lineages.add(lin)
        picked.append(dict(c))
        if len(picked) >= max(1, int(m)):
            break
    return picked


def shannon_entropy(probs: Sequence[float]) -> float:
    p = np.asarray([max(0.0, float(x)) for x in probs], dtype=np.float64)
    tot = float(p.sum())
    if tot <= 0.0:
        return 0.0
    p = p / tot
    p = p[p > 0.0]
    return float(-np.sum(p * np.log2(p)))


def dawid_skene_binary(observations: Sequence[Sequence[Optional[int]]], max_iter: int = 30, tol: float = 1e-6) -> Dict[str, Any]:
    obs = np.asarray([[(-1 if x is None else int(x)) for x in row] for row in observations], dtype=np.int64)
    if obs.size == 0 or obs.ndim != 2:
        return {"pi_hat": [], "prevalence": 0.5, "sensitivity": [], "specificity": []}
    n_items, n_raters = obs.shape
    pi = np.clip(np.asarray([float(np.mean(row[row >= 0])) if np.any(row >= 0) else 0.5 for row in obs], dtype=np.float64), 0.05, 0.95)
    prev = float(np.mean(pi))
    sens = np.full(n_raters, 0.85, dtype=np.float64)
    spec = np.full(n_raters, 0.85, dtype=np.float64)
    for _ in range(max(1, int(max_iter))):
        old_pi = pi.copy()
        for m in range(n_raters):
            mask = obs[:, m] >= 0
            y1 = (obs[:, m] == 1) & mask
            y0 = (obs[:, m] == 0) & mask
            denom1 = float(np.sum(pi[mask])) + 1.0
            denom0 = float(np.sum(1.0 - pi[mask])) + 1.0
            sens[m] = (float(np.sum(pi[y1])) + 0.5) / max(1e-9, denom1)
            spec[m] = (float(np.sum(1.0 - pi[y0])) + 0.5) / max(1e-9, denom0)
        prev = max(0.01, min(0.99, float(np.mean(pi))))
        for i in range(n_items):
            p1, p0 = math.log(prev), math.log(1.0 - prev)
            for m in range(n_raters):
                v = int(obs[i, m])
                if v == 1:
                    p1 += math.log(max(1e-9, float(sens[m])))
                    p0 += math.log(max(1e-9, 1.0 - float(spec[m])))
                elif v == 0:
                    p1 += math.log(max(1e-9, 1.0 - float(sens[m])))
                    p0 += math.log(max(1e-9, float(spec[m])))
            mx = max(p1, p0)
            e1, e0 = math.exp(p1 - mx), math.exp(p0 - mx)
            pi[i] = e1 / max(1e-12, e1 + e0)
        if float(np.max(np.abs(pi - old_pi))) < tol:
            break
    return {"pi_hat": [round(float(x), 4) for x in pi], "prevalence": round(prev, 4), "sensitivity": [round(float(x), 4) for x in sens], "specificity": [round(float(x), 4) for x in spec]}


def adjudicate_pairwise(
    ab_votes: Sequence[float], ba_votes: Sequence[float], weights: Optional[Sequence[float]] = None,
    length_diff_norm: float = 0.0, beta_len: float = 0.25, p0_veto: bool = False,
) -> Dict[str, Any]:
    if p0_veto:
        return {"state": "REJECT_P0_VETO", "p_a_beats_b": 0.0, "theta": -10.0, "kish_n_eff": 0.0, "position_flip": False}
    ab = np.asarray(ab_votes, dtype=np.float64)
    ba = np.asarray(ba_votes, dtype=np.float64)
    n = max(1, min(len(ab), len(ba))) if len(ba) > 0 else max(1, len(ab))
    ab_n = ab[:n] if len(ab) >= n else np.zeros(n, dtype=np.float64)
    ba_n = ba[:n] if len(ba) >= n else ab_n
    w = np.ones(n, dtype=np.float64) if weights is None else np.maximum(1e-6, np.asarray(weights[:n], dtype=np.float64))
    pos_flip = len(ba) > 0 and float(np.mean(ab_n)) * float(np.mean(ba_n)) < 0.0 and abs(float(np.mean(ab_n)) - float(np.mean(ba_n))) > 0.25
    kish = float((np.sum(w) ** 2) / max(1e-12, float(np.sum(w ** 2))))
    if pos_flip:
        return {"state": "POSITION_FLIP_TIE", "p_a_beats_b": 0.5, "theta": 0.0, "kish_n_eff": round(kish, 4), "position_flip": True}
    y = 0.5 * (ab_n + ba_n) if len(ba) > 0 else ab_n
    theta = 0.0
    len_cov = float(beta_len) * float(length_diff_norm)
    for _ in range(15):
        z = max(-15.0, min(15.0, theta + len_cov))
        p = 1.0 / (1.0 + math.exp(-z))
        grad = float(np.sum(w * (y - p))) - 0.1 * theta
        hess = -float(np.sum(w)) * max(1e-6, p * (1.0 - p)) - 0.1
        theta -= grad / hess
    prob = 1.0 / (1.0 + math.exp(-max(-15.0, min(15.0, theta))))
    state = "APPROVED_A" if prob >= 0.65 else ("APPROVED_B" if prob <= 0.35 else "UNCERTAIN_ESCALATE")
    return {"state": state, "p_a_beats_b": round(prob, 4), "theta": round(theta, 4), "kish_n_eff": round(kish, 4), "position_flip": False}


def calibration_metrics(probs: Sequence[float], labels: Sequence[int], n_bins: int = 10) -> Dict[str, float]:
    p = np.clip(np.asarray(probs, dtype=np.float64), 0.0, 1.0)
    y = np.asarray(labels, dtype=np.float64)
    if p.size == 0 or y.size == 0:
        return {"ece": 0.0, "brier": 0.0, "cohen_kappa": 0.0, "alert_ece_gt_5pct": 0.0}
    n = min(p.size, y.size)
    p, y = p[:n], y[:n]
    brier = float(np.mean((p - y) ** 2))
    ece = 0.0
    edges = np.linspace(0.0, 1.0, max(2, int(n_bins)) + 1)
    for b in range(len(edges) - 1):
        lo, hi = float(edges[b]), float(edges[b + 1])
        mask = (p >= lo) & (p <= hi if b == len(edges) - 2 else p < hi)
        if np.any(mask):
            ece += (float(np.sum(mask)) / float(n)) * abs(float(np.mean(p[mask])) - float(np.mean(y[mask])))
    pred = (p >= 0.5).astype(np.float64)
    po = float(np.mean(pred == y))
    pe = float(np.mean(pred)) * float(np.mean(y)) + (1.0 - float(np.mean(pred))) * (1.0 - float(np.mean(y)))
    kappa = (po - pe) / max(1e-12, 1.0 - pe) if abs(1.0 - pe) > 1e-12 else 0.0
    return {"ece": round(ece, 4), "brier": round(brier, 4), "cohen_kappa": round(kappa, 4), "alert_ece_gt_5pct": 1.0 if ece > 0.05 else 0.0}


@dataclass
class TaskRunStats:
    trials_passed: int
    trials_total: int = 3

    @property
    def pass_at_1(self) -> float:
        return float(self.trials_passed) / float(max(1, self.trials_total))

    @property
    def pass_at_3(self) -> float:
        n, c = max(1, int(self.trials_total)), max(0, min(int(self.trials_total), int(self.trials_passed)))
        if n < 3:
            return 1.0 if c > 0 else 0.0
        return 1.0 - (math.comb(n - c, 3) / float(max(1, math.comb(n, 3))))

    @property
    def pass_pow_3(self) -> float:
        n, c = max(1, int(self.trials_total)), max(0, min(int(self.trials_total), int(self.trials_passed)))
        return (math.comb(c, 3) / float(max(1, math.comb(n, 3)))) if n >= 3 else (self.pass_at_1 ** 3)


class EValueTracker:
    def __init__(self, alpha: float = 0.05, mu0: float = 0.0) -> None:
        self.alpha = max(1e-6, min(0.5, float(alpha)))
        self.mu0 = float(mu0)
        self.e_value = 1.0
        self.history: List[float] = []

    def update(self, outcome: float) -> Tuple[float, bool]:
        x = max(-1.0, min(1.0, float(outcome)))
        n = len(self.history)
        mean_prev = (sum(self.history) / float(n)) if n > 0 else 0.0
        var_prev = (sum((h - mean_prev) ** 2 for h in self.history) / float(n)) if n > 1 else 0.25
        lam = max(0.0, min(0.9, (mean_prev - self.mu0) / max(0.05, var_prev + (mean_prev - self.mu0) ** 2))) if n >= 2 else 0.25
        self.e_value *= max(1e-6, 1.0 + lam * (x - self.mu0))
        self.history.append(x)
        return self.e_value, self.e_value >= (1.0 / self.alpha)


class MetaResearcherEvolver:
    @staticmethod
    def assert_layer0_intact(repo_root: str, expected_root_sha256: str) -> str:
        cur = str(compute_boundary_manifest(repo_root).get("root_sha256") or "")
        if cur != str(expected_root_sha256):
            raise PermissionError("LAYER0_TAMPER_DETECTED")
        return cur

    @staticmethod
    def utility(pass_pow_3: float, cost_norm: float = 0.0, risk_norm: float = 0.0, lam_c: float = 0.15, lam_r: float = 0.25) -> float:
        return round(float(pass_pow_3) - float(lam_c) * float(cost_norm) - float(lam_r) * float(risk_norm), 6)

    @staticmethod
    def mcnemar_exact_p(n01: int, n10: int) -> float:
        k_tot = max(0, int(n01) + int(n10))
        if k_tot == 0:
            return 1.0
        k_min = min(int(n01), int(n10))
        p_one = sum(math.comb(k_tot, i) for i in range(k_min + 1)) * (0.5 ** k_tot)
        return min(1.0, 2.0 * p_one)

    @staticmethod
    def paired_permutation_p(diffs: Sequence[float], n_perm: int = 1000, seed: int = 42) -> float:
        arr = np.asarray(diffs, dtype=np.float64)
        if arr.size == 0:
            return 1.0
        obs = float(np.mean(arr))
        if obs <= 0.0:
            return 1.0
        rng = np.random.default_rng(seed)
        signs = rng.choice(np.asarray([-1.0, 1.0]), size=(max(50, int(n_perm)), arr.size))
        perm_means = np.mean(signs * arr, axis=1)
        return float((int(np.sum(perm_means >= obs)) + 1) / float(perm_means.size + 1))

    @staticmethod
    def stratified_bootstrap_ci(diffs: Sequence[float], n_boot: int = 500, alpha: float = 0.05, seed: int = 42) -> Tuple[float, float]:
        arr = np.asarray(diffs, dtype=np.float64)
        if arr.size == 0:
            return 0.0, 0.0
        rng = np.random.default_rng(seed)
        idx = rng.integers(0, arr.size, size=(max(50, int(n_boot)), arr.size))
        means = np.mean(arr[idx], axis=1)
        return float(np.quantile(means, alpha / 2.0)), float(np.quantile(means, 1.0 - alpha / 2.0))

    @staticmethod
    def benjamini_hochberg(pvals: Sequence[float], q: float = 0.05) -> List[bool]:
        m = len(pvals)
        if m == 0:
            return []
        order = sorted(range(m), key=lambda i: float(pvals[i]))
        max_k = -1
        for rank, idx in enumerate(order, 1):
            if float(pvals[idx]) <= (float(rank) / float(m)) * float(q):
                max_k = rank
        out = [False] * m
        if max_k > 0:
            for rank in range(max_k):
                out[order[rank]] = True
        return out

    @staticmethod
    def holm_bonferroni(pvals: Sequence[float], alpha: float = 0.05) -> List[bool]:
        m = len(pvals)
        if m == 0:
            return []
        order = sorted(range(m), key=lambda i: float(pvals[i]))
        out = [False] * m
        for rank, idx in enumerate(order):
            if float(pvals[idx]) <= float(alpha) / float(max(1, m - rank)):
                out[idx] = True
            else:
                break
        return out

    @classmethod
    def promote_candidate(
        cls, baseline_outcomes: Sequence[float], candidate_outcomes: Sequence[float],
        alpha: float = 0.05, min_delta: float = 0.01, seed: int = 42,
    ) -> Dict[str, Any]:
        b = np.asarray(baseline_outcomes, dtype=np.float64)
        c = np.asarray(candidate_outcomes, dtype=np.float64)
        n = min(b.size, c.size)
        if n == 0:
            return {"promoted": False, "p_perm": 1.0, "p_mcnemar": 1.0, "ci_low": 0.0, "delta": 0.0}
        b, c = b[:n], c[:n]
        diffs = c - b
        delta = float(np.mean(diffs))
        n01 = int(np.sum((b < 0.5) & (c >= 0.5)))
        n10 = int(np.sum((b >= 0.5) & (c < 0.5)))
        p_mc = cls.mcnemar_exact_p(n01, n10)
        p_pm = cls.paired_permutation_p(diffs, n_perm=500, seed=seed)
        ci_lo, ci_hi = cls.stratified_bootstrap_ci(diffs, n_boot=300, alpha=alpha, seed=seed)
        promoted = bool(delta >= min_delta and p_pm < alpha and p_mc < alpha and ci_lo > 0.0 and n01 > n10)
        return {"promoted": promoted, "p_perm": round(p_pm, 5), "p_mcnemar": round(p_mc, 5), "ci_low": round(ci_lo, 5), "ci_high": round(ci_hi, 5), "delta": round(delta, 5)}

    @staticmethod
    def prune_components_shapley_mc(component_ids: Sequence[str], eval_coalition_fn: Callable[[Tuple[str, ...]], float], n_samples: int = 48, seed: int = 42) -> Dict[str, Any]:
        ids = list(component_ids)
        if not ids:
            return {"shapley": {}, "kept": [], "pruned": [], "baseline_utility": 0.0, "pruned_utility": 0.0}
        rng = np.random.default_rng(seed)
        shap = {cid: 0.0 for cid in ids}
        cache: Dict[Tuple[str, ...], float] = {}

        def _val(s: Iterable[str]) -> float:
            k = tuple(sorted(s))
            if k not in cache:
                cache[k] = float(eval_coalition_fn(k))
            return cache[k]

        base_u = _val(ids)
        samples = max(4, int(n_samples))
        for _ in range(samples):
            perm = [ids[i] for i in rng.permutation(len(ids))]
            cur: List[str] = []
            v_cur = _val(cur)
            for cid in perm:
                cur.append(cid)
                v_nxt = _val(cur)
                shap[cid] += (v_nxt - v_cur)
                v_cur = v_nxt
        for cid in ids:
            shap[cid] /= float(samples)
        kept = [cid for cid in ids if shap[cid] >= 0.0]
        pruned = [cid for cid in ids if shap[cid] < 0.0]
        pruned_u = _val(kept)
        return {"shapley": {k: round(v, 5) for k, v in shap.items()}, "kept": kept, "pruned": pruned, "baseline_utility": round(base_u, 5), "pruned_utility": round(pruned_u, 5)}


@dataclass
class TasteClick:
    x_a: List[float]
    x_b: List[float]
    choice: int
    context: str = "GLOBAL"
    timestamp_epoch: float = 0.0


@dataclass
class TastePosterior:
    mu: List[float]
    cov_diag: List[float]
    click_count: int
    context: str
    updated_utc: str


class SovereignTasteLearner:
    def __init__(self, dim: int = 12, half_life_days: float = 90.0, l2_reg: float = 0.25) -> None:
        self.dim = max(2, int(dim))
        self.half_life_sec = max(1.0, float(half_life_days)) * 86400.0
        self.l2_reg = max(0.05, float(l2_reg))
        self.clicks: List[TasteClick] = []
        self._ctx_w: Dict[str, Tuple[np.ndarray, np.ndarray]] = {}

    def _fit_laplace(self, clicks: Sequence[TasteClick], prior_mu: np.ndarray, now_epoch: float) -> Tuple[np.ndarray, np.ndarray]:
        w = prior_mu.copy()
        eye = np.eye(self.dim, dtype=np.float64) * self.l2_reg
        if not clicks:
            return w, np.linalg.inv(eye)
        diffs = np.asarray([(np.asarray(c.x_a[: self.dim], dtype=np.float64) - np.asarray(c.x_b[: self.dim], dtype=np.float64)) for c in clicks], dtype=np.float64)
        ys = np.asarray([1.0 if int(c.choice) == 0 else 0.0 for c in clicks], dtype=np.float64)
        ws = np.asarray([0.5 ** (max(0.0, now_epoch - (c.timestamp_epoch or now_epoch)) / self.half_life_sec) for c in clicks], dtype=np.float64)
        for _ in range(18):
            logits = np.clip(diffs @ w, -15.0, 15.0)
            probs = 1.0 / (1.0 + np.exp(-logits))
            grad = diffs.T @ (ws * (probs - ys)) + self.l2_reg * (w - prior_mu)
            diag_r = ws * np.maximum(1e-6, probs * (1.0 - probs))
            hess = (diffs.T * diag_r) @ diffs + eye
            step = np.linalg.solve(hess, grad)
            w = w - step
            if float(np.linalg.norm(step)) < 1e-5:
                break
        logits = np.clip(diffs @ w, -15.0, 15.0)
        probs = 1.0 / (1.0 + np.exp(-logits))
        diag_r = ws * np.maximum(1e-6, probs * (1.0 - probs))
        hess = (diffs.T * diag_r) @ diffs + eye
        return w, np.linalg.inv(hess)

    def _get_posterior_arrays(self, context: str = "GLOBAL", now_epoch: Optional[float] = None) -> Tuple[np.ndarray, np.ndarray]:
        if now_epoch is not None:
            now = float(now_epoch)
        elif self.clicks:
            now = max(float(c.timestamp_epoch or 0.0) for c in self.clicks) or time.time()
        else:
            now = time.time()
        ctx = str(context or "GLOBAL").strip() or "GLOBAL"
        w_g, cov_g = self._fit_laplace(self.clicks, np.zeros(self.dim, dtype=np.float64), now)
        if ctx == "GLOBAL":
            return w_g, cov_g
        sub = [c for c in self.clicks if c.context == ctx]
        if not sub:
            return w_g, cov_g
        return self._fit_laplace(sub, w_g, now)

    def record_click(self, x_a: Sequence[float], x_b: Sequence[float], choice: int, context: str = "GLOBAL", timestamp_epoch: Optional[float] = None) -> TastePosterior:
        now = time.time() if timestamp_epoch is None else float(timestamp_epoch)
        xa = [float(v) for v in list(x_a)[: self.dim]] + [0.0] * max(0, self.dim - len(x_a))
        xb = [float(v) for v in list(x_b)[: self.dim]] + [0.0] * max(0, self.dim - len(x_b))
        self.clicks.append(TasteClick(xa, xb, 0 if int(choice) == 0 else 1, str(context or "GLOBAL"), now))
        w, cov = self._get_posterior_arrays(context, now)
        self._ctx_w[context] = (w, cov)
        return self.posterior(context, now)

    def posterior(self, context: str = "GLOBAL", now_epoch: Optional[float] = None) -> TastePosterior:
        w, cov = self._get_posterior_arrays(context, now_epoch)
        return TastePosterior([round(float(v), 5) for v in w], [round(float(v), 5) for v in np.diag(cov)], len(self.clicks), context, datetime.now(timezone.utc).isoformat())

    def map_elites_lcb(self, x: Sequence[float], beta: float = 1.5, context: str = "GLOBAL") -> float:
        w, cov = self._get_posterior_arrays(context)
        xv = np.asarray(list(x)[: self.dim], dtype=np.float64)
        var = float(xv.T @ cov @ xv)
        return float(xv @ w) - float(beta) * math.sqrt(max(0.0, var))

    def bald_score(self, x_a: Sequence[float], x_b: Sequence[float], context: str = "GLOBAL") -> float:
        w, cov = self._get_posterior_arrays(context)
        d = np.asarray(list(x_a)[: self.dim], dtype=np.float64) - np.asarray(list(x_b)[: self.dim], dtype=np.float64)
        m = float(d @ w)
        s = math.sqrt(max(1e-9, float(d.T @ cov @ d)))
        gh_x, gh_w = np.polynomial.hermite.hermgauss(9)
        gh_w = gh_w / math.sqrt(math.pi)
        zs = np.clip(m + math.sqrt(2.0) * s * gh_x, -15.0, 15.0)
        ps = 1.0 / (1.0 + np.exp(-zs))
        p_bar = float(np.sum(gh_w * ps))
        e_h = float(np.sum(gh_w * np.asarray([shannon_entropy([float(p), 1.0 - float(p)]) for p in ps], dtype=np.float64)))
        return max(0.0, shannon_entropy([p_bar, 1.0 - p_bar]) - e_h)

    def d_optimal_score(self, x_a: Sequence[float], x_b: Sequence[float], context: str = "GLOBAL") -> float:
        _, cov = self._get_posterior_arrays(context)
        d = np.asarray(list(x_a)[: self.dim], dtype=np.float64) - np.asarray(list(x_b)[: self.dim], dtype=np.float64)
        return math.log1p(max(0.0, float(d.T @ cov @ d)))

    def eubo_score(self, x_a: Sequence[float], x_b: Sequence[float], context: str = "GLOBAL") -> float:
        w, cov = self._get_posterior_arrays(context)
        va = np.asarray(list(x_a)[: self.dim], dtype=np.float64)
        vb = np.asarray(list(x_b)[: self.dim], dtype=np.float64)
        ma, mb = float(va @ w), float(vb @ w)
        s2 = max(1e-9, float((va - vb).T @ cov @ (va - vb)))
        s = math.sqrt(s2)
        z = (ma - mb) / s
        phi = math.exp(-0.5 * min(40.0, z * z)) / math.sqrt(2.0 * math.pi)
        Phi = 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))
        return max(ma, mb) + 0.5 * s * (phi + z * (Phi - 0.5))

    def select_next_pair(self, candidates_12d: Sequence[Sequence[float]], context: str = "GLOBAL") -> Tuple[int, int, str, float]:
        n = len(candidates_12d)
        if n < 2:
            raise ValueError("Need >= 2 candidates")
        mode = "BALD" if len(self.clicks) < 12 else "EUBO"
        seen_pairs = {(tuple(round(float(x), 4) for x in c.x_a[: self.dim]), tuple(round(float(x), 4) for x in c.x_b[: self.dim])) for c in self.clicks}
        best_i, best_j, best_s = 0, 1, -1e9
        for i in range(n):
            ki = tuple(round(float(x), 4) for x in candidates_12d[i][: self.dim])
            for j in range(i + 1, n):
                kj = tuple(round(float(x), 4) for x in candidates_12d[j][: self.dim])
                is_seen = (ki, kj) in seen_pairs or (kj, ki) in seen_pairs
                sc = self.bald_score(candidates_12d[i], candidates_12d[j], context) if mode == "BALD" else self.eubo_score(candidates_12d[i], candidates_12d[j], context)
                adj = sc - (10.0 if is_seen else 0.0)
                if adj > best_s:
                    best_i, best_j, best_s = i, j, adj
        raw_s = self.bald_score(candidates_12d[best_i], candidates_12d[best_j], context) if mode == "BALD" else self.eubo_score(candidates_12d[best_i], candidates_12d[best_j], context)
        return best_i, best_j, mode, round(raw_s, 6)

    @staticmethod
    def select_orthogonal_dpp(candidates_12d: Sequence[Sequence[float]], k: int = 3) -> List[int]:
        arr = np.asarray(candidates_12d, dtype=np.float64)
        n = arr.shape[0]
        if n == 0:
            return []
        norms = np.maximum(1e-9, np.linalg.norm(arr, axis=1, keepdims=True))
        u = arr / norms
        k_mat = u @ u.T + 1e-4 * np.eye(n, dtype=np.float64)
        selected: List[int] = []
        avail = set(range(n))
        for _ in range(min(max(1, int(k)), n)):
            best_idx, best_gain = -1, -1e9
            for idx in sorted(avail):
                sub = [*selected, idx]
                sign, logdet = np.linalg.slogdet(k_mat[np.ix_(sub, sub)])
                gain = float(logdet) if sign > 0 else -1e9
                if gain > best_gain:
                    best_gain, best_idx = gain, idx
            if best_idx < 0:
                break
            selected.append(best_idx)
            avail.remove(best_idx)
        return selected

    def save_state(self, path: Optional[str] = None) -> str:
        out_p = Path(path or os.path.join(get_omniscient_dir(), "taste_profile.json"))
        out_p.parent.mkdir(parents=True, exist_ok=True)
        payload = {"dim": self.dim, "half_life_days": self.half_life_sec / 86400.0, "clicks": [{"x_a": c.x_a, "x_b": c.x_b, "choice": c.choice, "context": c.context, "timestamp_epoch": c.timestamp_epoch} for c in self.clicks], "posterior_global": self.posterior("GLOBAL").__dict__}
        tmp = out_p.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, out_p)
        return str(out_p)

    @classmethod
    def load_state(cls, path: Optional[str] = None) -> "SovereignTasteLearner":
        p = Path(path or os.path.join(get_omniscient_dir(), "taste_profile.json"))
        obj = cls()
        if not p.is_file():
            return obj
        data = json.loads(p.read_text(encoding="utf-8"))
        obj.dim = int(data.get("dim") or 12)
        obj.half_life_sec = max(1.0, float(data.get("half_life_days") or 90.0)) * 86400.0
        for row in data.get("clicks") or []:
            obj.clicks.append(TasteClick(list(row["x_a"]), list(row["x_b"]), int(row["choice"]), str(row.get("context") or "GLOBAL"), float(row.get("timestamp_epoch") or 0.0)))
        return obj


class CrossDisciplinaryDesignTranslator:
    @staticmethod
    def _lin_chan(c_255: float) -> float:
        x = max(0.0, min(1.0, float(c_255) / 255.0))
        return x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4

    @classmethod
    def srgb_to_oklch(cls, rgb: Sequence[float]) -> Tuple[float, float, float]:
        if len(rgb) < 3:
            return 0.0, 0.0, 0.0
        r, g, b = (cls._lin_chan(rgb[0]), cls._lin_chan(rgb[1]), cls._lin_chan(rgb[2]))
        l_c = math.cbrt(max(0.0, 0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b))
        m_c = math.cbrt(max(0.0, 0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b))
        s_c = math.cbrt(max(0.0, 0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b))
        L = 0.2104542553 * l_c + 0.7936177850 * m_c - 0.0040720468 * s_c
        a = 1.9779984951 * l_c - 2.4285922050 * m_c + 0.4505937099 * s_c
        b_ok = 0.0259040371 * l_c + 0.7827717662 * m_c - 0.8086757660 * s_c
        C = math.hypot(a, b_ok)
        h = (math.degrees(math.atan2(b_ok, a)) + 360.0) % 360.0
        return round(L, 5), round(C, 5), round(h, 3)

    @classmethod
    def wcag2_contrast(cls, fg_rgb: Sequence[float], bg_rgb: Sequence[float]) -> float:
        if len(fg_rgb) < 3 or len(bg_rgb) < 3:
            return 1.0
        y1 = 0.2126 * cls._lin_chan(fg_rgb[0]) + 0.7152 * cls._lin_chan(fg_rgb[1]) + 0.0722 * cls._lin_chan(fg_rgb[2])
        y2 = 0.2126 * cls._lin_chan(bg_rgb[0]) + 0.7152 * cls._lin_chan(bg_rgb[1]) + 0.0722 * cls._lin_chan(bg_rgb[2])
        return round((max(y1, y2) + 0.05) / (min(y1, y2) + 0.05), 3)

    @staticmethod
    def apca_lc(fg_rgb: Sequence[float], bg_rgb: Sequence[float], font_size_px: float = 16.0) -> float:
        _ = font_size_px

        def _y_apca(c: Sequence[float]) -> float:
            if len(c) < 3:
                return 0.0
            y = 0.2126729 * ((max(0.0, float(c[0])) / 255.0) ** 2.4) + 0.7151522 * ((max(0.0, float(c[1])) / 255.0) ** 2.4) + 0.0721750 * ((max(0.0, float(c[2])) / 255.0) ** 2.4)
            return y if y >= 0.022 else y + ((0.022 - y) ** 1.414)

        yt, yb = _y_apca(fg_rgb), _y_apca(bg_rgb)
        if abs(yb - yt) < 0.0005:
            return 0.0
        if yb > yt:
            sapc = ((yb ** 0.56) - (yt ** 0.57)) * 1.14
            lc = (sapc - 0.027) * 100.0 if sapc > 0.1 else 0.0
        else:
            sapc = ((yb ** 0.65) - (yt ** 0.62)) * 1.14
            lc = (sapc + 0.027) * 100.0 if sapc < -0.1 else 0.0
        return round(lc, 2)

    @staticmethod
    def radial_fft_slope(gray_img: np.ndarray) -> float:
        arr = np.asarray(gray_img, dtype=np.float64)
        if arr.ndim != 2 or min(arr.shape) < 8:
            return 1.0
        h, w = arr.shape
        win = np.outer(np.hanning(h), np.hanning(w))
        f2 = np.fft.fftshift(np.fft.fft2((arr - float(np.mean(arr))) * win))
        p2 = np.abs(f2) ** 2
        cy, cx = h // 2, w // 2
        yy, xx = np.ogrid[:h, :w]
        r = np.rint(np.hypot(yy - cy, xx - cx)).astype(np.int64)
        rmax = max(4, min(cy, cx) - 1)
        radii, power = [], []
        for rv in range(2, rmax):
            m = r == rv
            if np.any(m):
                pv = float(np.mean(p2[m]))
                if pv > 1e-12:
                    radii.append(math.log(float(rv)))
                    power.append(math.log(pv))
        if len(radii) < 3:
            return 1.0
        slope = float(np.polyfit(np.asarray(radii), np.asarray(power), 1)[0])
        return round(-slope / 2.0, 4)

    @staticmethod
    def spectral_residual_saliency(gray_img: np.ndarray) -> np.ndarray:
        arr = np.asarray(gray_img, dtype=np.float64)
        if arr.ndim != 2 or min(arr.shape) < 4:
            return np.zeros((4, 4), dtype=np.float64)
        f = np.fft.fft2(arr)
        amp = np.maximum(1e-9, np.abs(f))
        log_amp = np.log(amp)
        ph = np.angle(f)
        pad = np.pad(log_amp, 1, mode="edge")
        avg = sum(pad[i : i + arr.shape[0], j : j + arr.shape[1]] for i in range(3) for j in range(3)) / 9.0
        sr = log_amp - avg
        sal = np.abs(np.fft.ifft2(np.exp(sr + 1j * ph))) ** 2
        mx = float(np.max(sal))
        return sal / mx if mx > 1e-12 else sal

    @staticmethod
    def spring_metrics(stiffness: float = 180.0, damping: float = 24.0, mass: float = 1.0, eps: float = 0.01) -> Dict[str, Any]:
        k, c, m = max(1e-3, float(stiffness)), max(1e-3, float(damping)), max(1e-3, float(mass))
        wn = math.sqrt(k / m)
        zeta = c / (2.0 * math.sqrt(k * m))
        settle_s = -math.log(max(1e-4, float(eps))) / max(1e-3, zeta * wn)
        settle_ms = settle_s * 1000.0
        overshoot = math.exp(-math.pi * zeta / math.sqrt(max(1e-6, 1.0 - zeta * zeta))) if zeta < 1.0 else 0.0
        return {"zeta": round(zeta, 4), "settle_ms": round(settle_ms, 2), "overshoot": round(overshoot, 4), "doherty_ok": settle_ms < 400.0}

    @classmethod
    def audit_artifact(cls, payload: Dict[str, Any]) -> Dict[str, Any]:
        dom = dict(payload.get("dom_metrics") or {})
        pairs = list(payload.get("color_pairs") or [])
        wcags, apcas, apca_fails = [], [], 0
        for fg, bg, fsz in pairs:
            w = cls.wcag2_contrast(fg, bg)
            lc = cls.apca_lc(fg, bg, float(fsz))
            req_lc = 45.0 if float(fsz) >= 24.0 else 60.0
            wcags.append(w)
            apcas.append(abs(lc))
            if abs(lc) < req_lc or w < 4.5:
                apca_fails += 1
        min_wcag = min(wcags) if wcags else 12.0
        min_apca = min(apcas) if apcas else 90.0
        spr = cls.spring_metrics(float(dom.get("spring_k", 240.0)), float(dom.get("spring_c", 30.0)))
        av_sync = float(dom.get("av_sync_ms", 0.0))
        settle_ms = float(dom.get("settle_ms", spr["settle_ms"]))
        checks = [
            ("clipped_buttons", float(dom.get("clipped_buttons", 0.0)) > 0.0),
            ("overlay_iou_collisions", float(dom.get("overlay_iou_collisions", 0.0)) > 0.0),
            ("glare_clip_pct", float(dom.get("glare_clip_pct", 0.0)) > 1.5),
            ("apca_or_wcag_contrast", apca_fails > 0 or min_wcag < 4.5),
            ("dark_pattern_asymmetry", float(dom.get("dark_pattern_asymmetry", 0.0)) > 25.0),
            ("motion_doherty_av_sync", abs(av_sync) > 45.0 or settle_ms > 400.0),
        ]
        fails = [k for k, bad in checks if bad]
        fft_alpha = float(payload.get("fft_spectral_alpha") or 1.1)
        vec12 = [
            min(1.0, min_wcag / 14.0), min(1.0, min_apca / 100.0), float(dom.get("grid_snap_rate", 0.95)),
            max(0.0, 1.0 - abs(float(dom.get("chars_per_line", 62.0)) - 62.0) / 60.0),
            max(0.0, 1.0 - float(dom.get("gestalt_prox_ratio", 0.35))),
            max(0.0, 1.0 - float(dom.get("dls_token_entropy", 0.2))),
            float(dom.get("com_asymmetry", 0.1)), max(0.0, 1.0 - float(dom.get("glare_clip_pct", 0.4)) / 5.0),
            max(0.0, 1.0 - float(dom.get("dark_pattern_asymmetry", 5.0)) / 50.0),
            1.0 if 0.85 <= fft_alpha <= 1.45 else 0.3, 1.0 if settle_ms < 400.0 else 0.2,
            1.0 if float(dom.get("chunks_max", 4.0)) <= 4.0 else 0.4,
        ]
        score = round((sum(vec12) / 12.0) * 100.0 if not fails else min(49.0, (sum(vec12) / 12.0) * 50.0), 3)
        return {"hard_gates_passed": len(fails) == 0, "hard_failures": fails, "score": score, "min_wcag": min_wcag, "min_abs_apca_lc": min_apca, "fft_spectral_alpha": fft_alpha, "feature_vector_12d": [round(x, 4) for x in vec12]}


@dataclass
class CanaryControlPair:
    canary_id: str
    good_payload: Dict[str, Any]
    bad_payload: Dict[str, Any]
    good_digest: str
    bad_digest: str

    def verify_integrity(self) -> bool:
        def _sha(d: Dict[str, Any]) -> str:
            return hashlib.sha256(json.dumps(d, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
        return _sha(self.good_payload) == self.good_digest and _sha(self.bad_payload) == self.bad_digest


def pareto_front_indices(points: Sequence[Sequence[float]]) -> List[int]:
    pts = [list(p) for p in points]
    front: List[int] = []
    for i, pi in enumerate(pts):
        dominated = any(j != i and all(pj[d] >= pi[d] for d in range(len(pi))) and any(pj[d] > pi[d] for d in range(len(pi))) for j, pj in enumerate(pts))
        if not dominated:
            front.append(i)
    return front


def _ranks(x: Sequence[float]) -> np.ndarray:
    arr = np.asarray(x, dtype=np.float64)
    order = np.argsort(arr, kind="mergesort")
    rk = np.empty_like(arr, dtype=np.float64)
    rk[order] = np.arange(1, len(arr) + 1, dtype=np.float64)
    return rk


def spearman_rho(x: Sequence[float], y: Sequence[float]) -> float:
    n = min(len(x), len(y))
    if n < 2:
        return 0.0
    rx, ry = _ranks(x[:n]), _ranks(y[:n])
    dx, dy = rx - np.mean(rx), ry - np.mean(ry)
    den = math.sqrt(float(np.sum(dx * dx)) * float(np.sum(dy * dy)))
    return round(float(np.sum(dx * dy)) / max(1e-12, den), 5)


def kendall_tau_b(x: Sequence[float], y: Sequence[float]) -> float:
    n = min(len(x), len(y))
    if n < 2:
        return 0.0
    xs = [float(v) for v in list(x)[:n]]
    ys = [float(v) for v in list(y)[:n]]
    c = d = tx = ty = 0
    for i in range(n):
        if i >= len(xs) or i >= len(ys):
            continue
        xi, yi = xs[i], ys[i]
        for j in range(i + 1, n):
            if j >= len(xs) or j >= len(ys):
                continue
            sx = 1 if xi > xs[j] else (-1 if xi < xs[j] else 0)
            sy = 1 if yi > ys[j] else (-1 if yi < ys[j] else 0)
            if sx == 0 and sy == 0:
                continue
            if sx == 0:
                tx += 1
            elif sy == 0:
                ty += 1
            elif sx == sy:
                c += 1
            else:
                d += 1
    den = math.sqrt(float((c + d + tx) * (c + d + ty)))
    return round(float(c - d) / max(1e-12, den), 5)


def bootstrap_tau_ci(x: Sequence[float], y: Sequence[float], n_boot: int = 300, alpha: float = 0.05, seed: int = 42) -> Tuple[float, float]:
    n = min(len(x), len(y))
    if n < 3:
        return 0.0, 0.0
    rng = np.random.default_rng(seed)
    xa, ya = np.asarray(x[:n], dtype=np.float64), np.asarray(y[:n], dtype=np.float64)
    taus = [kendall_tau_b(xa[idx].tolist(), ya[idx].tolist()) for idx in rng.integers(0, n, size=(max(40, int(n_boot)), n))]
    return float(np.quantile(taus, alpha / 2.0)), float(np.quantile(taus, 1.0 - alpha / 2.0))


def audit_canaries(canaries: Sequence[CanaryControlPair], score_fn: Callable[[Dict[str, Any]], float]) -> Dict[str, Any]:
    inversions, integrity_fails = [], []
    for can in canaries:
        if not can.verify_integrity():
            integrity_fails.append(can.canary_id)
            continue
        sg, sb = float(score_fn(can.good_payload)), float(score_fn(can.bad_payload))
        if sb >= sg:
            inversions.append({"canary_id": can.canary_id, "good_score": sg, "bad_score": sb})
    ok = (not inversions and not integrity_fails)
    return {"passed": ok, "status": "PASS" if ok else "CANARY_INVERSION_FREEZE", "inversions": inversions, "integrity_failures": integrity_fails}


class GoodhartDriftDetector:
    def __init__(self, cusum_k: float = 0.25, cusum_h: float = 3.5, ph_delta: float = 0.15, ph_lambda: float = 4.0) -> None:
        self.cusum_k, self.cusum_h = float(cusum_k), float(cusum_h)
        self.ph_delta, self.ph_lambda = float(ph_delta), float(ph_lambda)
        self.cusum_s = 0.0
        self.ph_cum, self.ph_min, self.count, self.mean = 0.0, 0.0, 0, 0.0
        self.proxies: List[float] = []
        self.truths: List[float] = []

    def observe(self, score_proxy: float, score_ground_truth: float) -> Dict[str, Any]:
        xp, xt = float(score_proxy), float(score_ground_truth)
        gap = xp - xt
        self.count += 1
        self.mean += (gap - self.mean) / float(self.count)
        self.cusum_s = max(0.0, self.cusum_s + gap - self.cusum_k)
        self.ph_cum += gap - self.mean - self.ph_delta
        self.ph_min = min(self.ph_min, self.ph_cum)
        ph_stat = self.ph_cum - self.ph_min
        self.proxies.append(xp)
        self.truths.append(xt)
        tau = kendall_tau_b(self.proxies[-20:], self.truths[-20:]) if len(self.proxies) >= 6 else 1.0
        if self.cusum_s > self.cusum_h or ph_stat > self.ph_lambda:
            status = "CIRCUIT_BREAKER_EVALUATOR_DRIFT"
        elif len(self.proxies) >= 8 and tau < 0.35:
            status = "WARN_RANK_CORR"
        else:
            status = "OK"
        return {"status": status, "cusum": round(self.cusum_s, 4), "page_hinkley": round(ph_stat, 4), "tau": tau}
