"""Suite Ronda 21: El Aleph Omniscient Singularity (T1-T7 + Deep Research #1/#2 + Cableado Vivo)."""
from __future__ import annotations

import asyncio
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading

import httpx
import numpy as np
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_1_kronos01_v4_goodhart_immunity_canary_and_live_browser_dom_gates(tmp_path: Path) -> None:
    from aleph_core.omniscient.council_taste_goodhart import (
        CanaryControlPair,
        CrossDisciplinaryDesignTranslator,
        audit_canaries,
    )
    from aleph_core.visual.browser_auditor import VisualBrowserAuditor

    canary_file = Path.home() / ".aleph" / "omniscient" / "canaries" / "canary_kronos01_v4.json"
    assert canary_file.is_file()
    cp = CanaryControlPair(**json.loads(canary_file.read_text(encoding="utf-8")))
    assert cp.verify_integrity() is True

    assert CrossDisciplinaryDesignTranslator.wcag2_contrast([118, 118, 118], [0, 0, 0]) >= 4.5
    assert abs(CrossDisciplinaryDesignTranslator.apca_lc([118, 118, 118], [0, 0, 0], 60.0)) < 40.0
    l_blue = CrossDisciplinaryDesignTranslator.srgb_to_oklch((0, 0, 255))[0]
    l_yellow = CrossDisciplinaryDesignTranslator.srgb_to_oklch((255, 255, 0))[0]
    assert (l_yellow - l_blue) > 0.50

    rng = np.random.default_rng(7)
    n_sz = 64
    fy = np.fft.fftfreq(n_sz)[:, None]
    fx = np.fft.fftfreq(n_sz)[None, :]
    rad = np.maximum(1e-3, np.hypot(fy, fx))
    spectrum = (rng.normal(size=(n_sz, n_sz)) + 1j * rng.normal(size=(n_sz, n_sz))) / (rad ** 1.1)
    synth_1f = np.real(np.fft.ifft2(spectrum))
    alpha = CrossDisciplinaryDesignTranslator.radial_fft_slope(synth_1f)
    assert 0.85 <= alpha <= 1.45

    sal_in = np.zeros((32, 32), dtype=np.float64)
    sal_in[14:18, 14:18] = 1.0
    sal = CrossDisciplinaryDesignTranslator.spectral_residual_saliency(sal_in)
    assert sal.shape == (32, 32) and float(np.max(sal)) > 0.5
    assert CrossDisciplinaryDesignTranslator.spring_metrics(240.0, 30.0)["doherty_ok"] is True

    bad_res = CrossDisciplinaryDesignTranslator.audit_artifact(cp.bad_payload)
    good_res = CrossDisciplinaryDesignTranslator.audit_artifact(cp.good_payload)
    assert bad_res["hard_gates_passed"] is False
    assert good_res["hard_gates_passed"] is True

    assert audit_canaries([cp], lambda p: float(CrossDisciplinaryDesignTranslator.audit_artifact(p)["score"]))["passed"] is True
    bad_eval = audit_canaries([cp], lambda p: float(p.get("legacy_linear_pqi", 0.0)))
    assert bad_eval["passed"] is False and bad_eval["status"] == "CANARY_INVERSION_FREEZE"

    html_sample = (
        "<!doctype html><html lang='en'><body style='background:#0f172a;color:#e2e8f0;margin:0;padding:24px'>"
        "<section><h1>Sovereign Design</h1><p>High contrast legible paragraph for perceptual DOM telemetry verification.</p>"
        "<button style='padding:8px 16px;background:#38bdf8;color:#0f172a'>Verify</button></section></body></html>"
    )
    rep = VisualBrowserAuditor(str(REPO_ROOT)).audit(html_content=html_sample, output_root=str(tmp_path), capture_scroll_storyboard=False).to_dict()
    og = rep.get("omniscient_design_gates") or {}
    assert og.get("hard_gates_passed") is True
    assert isinstance(og.get("feature_vector_12d"), list) and len(og["feature_vector_12d"]) == 12


def test_2_cross_family_council_cot_censorship_lineage_btl_and_dawid_skene() -> None:
    from aleph_core.omniscient.council_taste_goodhart import (
        SanitizedTracePacket,
        adjudicate_pairwise,
        calibration_metrics,
        dawid_skene_binary,
        select_orthogonal_panel,
    )

    raw = (
        "<think>secret chain of thought</think>\n"
        "<scratchpad>internal step</scratchpad>\n"
        "Chain of Thought: leaked reasoning line\n"
        "Model gpt-4o cited https://verified.example/spec and https://hallucinated.bad/leak"
    )
    pkt = SanitizedTracePacket.from_raw(raw, verified_urls=["https://verified.example/spec"])
    assert "secret chain of thought" not in pkt.sanitized_text
    assert "internal step" not in pkt.sanitized_text
    assert "leaked reasoning line" not in pkt.sanitized_text
    assert "gpt-4o" not in pkt.sanitized_text
    assert "https://verified.example/spec" in pkt.sanitized_text
    assert "https://hallucinated.bad/leak" not in pkt.sanitized_text

    panel = select_orthogonal_panel([
        {"model_id": "m1", "family": "gemini", "lineage_id": "gemini"},
        {"model_id": "m2", "family": "qwen_distill", "lineage_id": "gemini"},
        {"model_id": "m3", "family": "anthropic", "lineage_id": "claude"},
        {"model_id": "m4", "family": "openai", "lineage_id": "gpt"},
        {"model_id": "m5", "family": "mistral", "lineage_id": "mistral"},
    ], generator_family="gemini", m=3)
    assert len(panel) == 3
    assert all(p["family"] != "gemini" and p["lineage_id"] != "gemini" for p in panel)

    flip = adjudicate_pairwise([1.0, 1.0, 0.8], [-1.0, -0.9, -1.0])
    assert flip["state"] == "POSITION_FLIP_TIE"
    veto = adjudicate_pairwise([1.0, 1.0], [1.0, 1.0], p0_veto=True)
    assert veto["state"] == "REJECT_P0_VETO"
    ok_btl = adjudicate_pairwise([1.0, 1.0, 0.8], [0.9, 1.0, 0.9], weights=[1.0, 1.0, 1.0])
    assert ok_btl["state"] == "APPROVED_A" and ok_btl["kish_n_eff"] > 2.5

    obs = [[1, 1, 1], [1, 1, 0], [0, 0, 0], [0, 0, 1], [1, 1, 1], [0, 0, 0]]
    ds = dawid_skene_binary(obs)
    assert ds["pi_hat"][0] > 0.8 and ds["pi_hat"][2] < 0.2
    cal = calibration_metrics([0.95, 0.95, 0.95, 0.95], [1, 0, 0, 0])
    assert cal["ece"] > 0.05 and cal["alert_ece_gt_5pct"] == 1.0


def test_3_anti_phacking_evolution_pass3_evalues_and_shapley_mc_pruning(tmp_path: Path) -> None:
    from aleph_core.omniscient.council_taste_goodhart import (
        EValueTracker,
        MetaResearcherEvolver,
        TaskRunStats,
    )
    from aleph_core.security.immutable_boundary import IMMUTABLE_LAYER0_RELPATHS, compute_boundary_manifest

    st = TaskRunStats(trials_passed=2, trials_total=3)
    assert st.pass_at_3 == 1.0 and st.pass_pow_3 == 0.0
    assert TaskRunStats(3, 3).pass_pow_3 == 1.0

    rng = np.random.default_rng(123)
    false_proms = 0
    for s_i in range(50):
        base = rng.binomial(1, 0.60, size=120).astype(float)
        cand = rng.binomial(1, 0.60, size=120).astype(float)
        if MetaResearcherEvolver.promote_candidate(base, cand, seed=s_i)["promoted"]:
            false_proms += 1
    assert false_proms <= 3

    ev = EValueTracker(alpha=0.05, mu0=0.0)
    rejected = False
    for _ in range(30):
        _, rej = ev.update(-0.05)
        rejected = rejected or rej
    assert rejected is False

    sandbox_repo = Path(os.path.join(str(tmp_path), "layer0_sandbox"))
    l0_sorted = sorted(IMMUTABLE_LAYER0_RELPATHS)
    for rel in l0_sorted:
        dst = Path(os.path.join(str(sandbox_repo), rel))
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(os.path.join(str(REPO_ROOT), rel), dst)
    base_sha = str(compute_boundary_manifest(str(sandbox_repo))["root_sha256"])
    assert MetaResearcherEvolver.assert_layer0_intact(str(sandbox_repo), base_sha) == base_sha
    tamper_f = Path(os.path.join(str(sandbox_repo), l0_sorted[0]))
    tamper_f.write_bytes(tamper_f.read_bytes() + b" ")
    with pytest.raises(PermissionError, match="LAYER0_TAMPER_DETECTED"):
        MetaResearcherEvolver.assert_layer0_intact(str(sandbox_repo), base_sha)

    def _coalition(cset: tuple[str, ...]) -> float:
        score = 0.50
        if "helpful_a" in cset:
            score += 0.25
        if "harmful_bloat" in cset:
            score -= 0.15
        return score

    sh_res = MetaResearcherEvolver.prune_components_shapley_mc(["helpful_a", "harmful_bloat"], _coalition, n_samples=24)
    assert "harmful_bloat" in sh_res["pruned"]
    assert (sh_res["pruned_utility"] - sh_res["baseline_utility"]) >= 0.05


def test_4_sovereign_taste_learner_10_clicks_bald_dpp3_and_bitemporal_drift(tmp_path: Path) -> None:
    from aleph_core.omniscient.council_taste_goodhart import SovereignTasteLearner, spearman_rho

    rng = np.random.default_rng(42)
    basis = rng.normal(size=(4, 12))
    basis /= np.linalg.norm(basis, axis=1, keepdims=True)
    pool = (rng.uniform(-1.5, 1.5, size=(24, 4)) @ basis).tolist()
    true_w = 2.5 * basis[0] - 2.0 * basis[1] + 1.5 * basis[2] + 0.8 * basis[3]

    learner = SovereignTasteLearner(dim=12, l2_reg=0.25)
    now_t = 1_700_000_000.0
    for step in range(10):
        ia, ib, _mode, _ = learner.select_next_pair(pool, context="UI_SPEC")
        xa, xb = np.asarray(pool[ia]), np.asarray(pool[ib])
        choice = 0 if float(xa @ true_w) >= float(xb @ true_w) else 1
        learner.record_click(xa.tolist(), xb.tolist(), choice, context="UI_SPEC", timestamp_epoch=now_t + step)

    post = learner.posterior("UI_SPEC", now_epoch=now_t + 20.0)
    mu = np.asarray(post.mu, dtype=np.float64)
    rho = spearman_rho([float(np.asarray(x) @ true_w) for x in pool], [float(np.asarray(x) @ mu) for x in pool])
    assert rho >= 0.78

    r_rand = np.random.default_rng(7)
    rand_learner = SovereignTasteLearner(dim=12, l2_reg=0.25)
    for step in range(10):
        ia, ib = r_rand.choice(len(pool), size=2, replace=False)
        choice = 0 if float(np.asarray(pool[ia]) @ true_w) >= float(np.asarray(pool[ib]) @ true_w) else 1
        rand_learner.record_click(pool[ia], pool[ib], choice, context="UI_SPEC", timestamp_epoch=now_t + step)
    mu_rand = np.asarray(rand_learner.posterior("UI_SPEC", now_epoch=now_t + 20.0).mu, dtype=np.float64)
    rho_rand = spearman_rho([float(np.asarray(x) @ true_w) for x in pool], [float(np.asarray(x) @ mu_rand) for x in pool])
    assert rho >= rho_rand

    full_pool = rng.uniform(-1.0, 1.0, size=(24, 12)).tolist()
    dpp_idx = learner.select_orthogonal_dpp(full_pool, k=3)
    assert len(dpp_idx) == 3
    vecs = [np.asarray(full_pool[i]) / max(1e-9, float(np.linalg.norm(full_pool[i]))) for i in dpp_idx]
    cos_vals = [abs(float(vecs[i] @ vecs[j])) for i in range(3) for j in range(i + 1, 3)]
    assert (sum(cos_vals) / float(len(cos_vals))) < 0.20

    stale_t = now_t - (90.0 * 86400.0)
    decayed = 0.5 ** ((now_t - stale_t) / learner.half_life_sec)
    assert abs(decayed - 0.5) < 0.01

    st_file = str(tmp_path / "taste_profile.json")
    learner.save_state(st_file)
    reloaded = SovereignTasteLearner.load_state(st_file)
    assert len(reloaded.clicks) == 10


def test_5_goodhart_drift_detector_cusum_page_hinkley_and_kendall_tau() -> None:
    from aleph_core.omniscient.council_taste_goodhart import GoodhartDriftDetector, bootstrap_tau_ci, kendall_tau_b

    det = GoodhartDriftDetector()
    for t in range(40):
        v = float(t % 10) / 10.0
        st = det.observe(v, v)
        assert st["status"] == "OK"

    fired_step = None
    for s in range(1, 20):
        st = det.observe(0.95, 0.10)
        if st["status"] == "CIRCUIT_BREAKER_EVALUATOR_DRIFT":
            fired_step = s
            break
    assert fired_step is not None and fired_step <= 15

    lo, hi = bootstrap_tau_ci([1, 2, 3, 4, 5, 6], [1, 2, 3, 4, 5, 6])
    assert kendall_tau_b([1, 2, 3], [1, 2, 3]) == 1.0 and lo >= 0.5 and hi <= 1.0


def test_6_deep_research_anti_dilution_epc_aw_saturation_neff_inquisitor_and_live_pack(tmp_path: Path) -> None:
    from aleph_core.omniscient.research_security import (
        CampaignDAGController,
        ClarificationCandidate,
        PerLegFloorMetrics,
        RingObservation,
        SourceDocument,
        check_hard_floor,
        compute_effective_independent_sources,
        evaluate_pre_campaign_gate,
        evaluate_saturation,
        run_depth_inquisitor,
        select_plan_epc_aw,
    )

    idx_ips, idx_pl, div = select_plan_epc_aw({"gemini": [0.9, 0.6, 0.5], "claude": [0.2, 0.9, 0.7], "gpt": [0.2, 0.85, 0.6]}, "gemini")
    assert idx_pl == 0 and idx_ips == 1 and div is True
    gate = evaluate_pre_campaign_gate([ClarificationCandidate("q1", "Confirm target scope?", True, 0.9, 10, 8, 0.40)], [0.5, 0.5], ips_plan_diverged=div)
    assert gate["mandatory"] is True and gate["should_ask"] is True

    dag = CampaignDAGController("camp-1", 100_000, b_max=2, d_max=2)
    dag.add_root_leg("r0", "Analyze SQLite WAL vs DELETE read-only safety invariants")
    ok_sp, rsn, _ = dag.spawn_emergent_leg("r0", "e1", "Verify FTS5 immutable mode lock behavior", 12000, primary_sources=2, kg_bridges=2)
    assert ok_sp is True and rsn == "SPAWNED"
    assert dag.record_http_429("example.org", attempt=2, now_epoch=100.0) == 4.0
    assert dag.acquire_lease("r0", "w1", ttl_sec=5.0, now_epoch=100.0) is True
    assert dag.reclaim_expired_leases(now_epoch=110.0) == ["r0"]

    base_txt = "RFC 9728 OAuth protected resource metadata requires explicit canonical audience verification sha256 pin check " * 8
    copies = [SourceDocument(f"c{i}", f"https://mirror{i}.example", base_txt, citations=("c0",) if i > 0 else (), is_official_spec=(i == 0), has_tables_or_code=True) for i in range(6)]
    assert compute_effective_independent_sources(copies) <= 1.25

    roots = [
        SourceDocument("r1", "https://a.example", ("alpha canonical z3 solver invariant verification table 1.2 " * 14), is_official_spec=True, has_tables_or_code=True),
        SourceDocument("r2", "https://b.example", ("beta postgresql row level security with check tenant isolation 2.4 " * 14), is_official_spec=True, has_tables_or_code=True),
        SourceDocument("r3", "https://c.example", ("gamma psychophysics oklab apca contrast spring doherty 3.8 " * 14), is_official_spec=True, has_tables_or_code=True),
    ]
    assert compute_effective_independent_sources(roots) == 3.0

    sat = evaluate_saturation(RingObservation(ring=3, n_eff=3.0, delta_n_eff=0.01, f1=1, f2=12, observed_species=25, total_mentions=80), prev_delta_i=0.02, floor_passed=True)
    assert sat.saturated is True

    fl_metrics = PerLegFloorMetrics(n_eff=3.0, primary_ratio=0.6, contradiction_checked=1.0, tokens_spent=16000, entity_coverage=0.85, evidence_density=0.75)
    assert check_hard_floor(fl_metrics)[0] is True
    with pytest.raises(ValueError, match="CROSS_PROVIDER_REQUIRED"):
        run_depth_inquisitor("obj", "gemini", "gemini", fl_metrics, [], lambda p: {})
    inq = run_depth_inquisitor("Verify RLS", "gemini", "anthropic", fl_metrics, [{"claim": "FORCE RLS enabled"}], lambda p: {"ok": True})
    assert inq["passed"] is True

    from aleph_core.omniscient.research_security import OmniscientCampaignRunner

    pages = {
        "/p1": b"<html><body><h1>Z3 Invariant</h1><p>" + (b"formal smt constraint verification immutable sqlite delete mode proof sha256 " * 8) + b"</p></body></html>",
        "/p2": b"<html><body><h1>Supabase RLS</h1><p>" + (b"postgresql force row level security policy auth uid tenant isolation audit " * 8) + b"</p></body></html>",
    }

    class _H(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            body = pages.get(self.path, b"<html><body>empty</body></html>")
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, _fmt: str, *_args: object) -> None:
            return

    srv = HTTPServer(("127.0.0.1", 0), _H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        runner = OmniscientCampaignRunner(str(REPO_ROOT), packs_root=str(tmp_path / "packs"))
        ing = runner.ingest_urls_to_pack("r21-live", [f"http://127.0.0.1:{srv.server_port}/p1", f"http://127.0.0.1:{srv.server_port}/p2"], allow_local_for_test=True)
    finally:
        srv.shutdown()
        srv.server_close()
    assert ing["ok"] is True and ing["sqlite"]["journal_mode"] == "delete"
    hits = runner.query_domain_pack("r21-live", "postgresql tenant isolation")
    assert len(hits) >= 1 and "p2" in hits[0]["url"]


def test_7_forge_mutation_testing_camel_tether_rollback_errand_and_supabase_rls() -> None:
    from aleph_core.omniscient.research_security import (
        SUPABASE_OMNISCIENT_SQL,
        AcquisitionAction,
        BitemporalClaimNode,
        BitemporalTetherMemory,
        CapabilityGap,
        LocalToolMatch,
        TaintedValue,
        TrustLevel,
        check_forged_code_ast_invariants,
        decide_capability_strategy,
        enforce_camel_tool_policy,
        evaluate_graduation_gate,
        generate_ast_mutants,
        verify_mcp_manifest_pin,
    )
    from aleph_core.verification.z3_prover import SupabaseDeepRLSAndSecurityDefinerProver

    act, _tid, sc = decide_capability_strategy(CapabilityGap("g1", "math", "eval"), [LocalToolMatch("weak", 0.3, 0.4)])
    assert act == AcquisitionAction.FORGE_NEW and sc < 0.55

    assert verify_mcp_manifest_pin("srv1", {"tools": ["a"]}, "0" * 64)["status"] == "RUG_PULL_DETECTED"
    clean_fn = "def safe_add(a: int, b: int) -> int:\n    flag = True\n    if a < 0:\n        return b\n    return a + b\n"
    assert check_forged_code_ast_invariants(clean_fn)[0] is True
    assert check_forged_code_ast_invariants("import sub" + "process\n")[0] is False
    muts = generate_ast_mutants(clean_fn)
    assert len(muts) >= 3
    assert evaluate_graduation_gate(clean_fn, kill_rate=0.80, mutants_total=5, skillspector_crit_high=0, tasks_passed=2, tfidf_similarity=0.20)[0] is True

    tv_untrusted = TaintedValue("raw", TrustLevel.EXTERNAL, ("no_exec",), ("web",))
    with pytest.raises(PermissionError, match="DENIED_ASI06_NON_AMPLIFICATION"):
        tv_untrusted.derive("elevated", requested_trust=TrustLevel.SYSTEM)
    assert enforce_camel_tool_policy("http_send", {"body": tv_untrusted}, is_sink_egress=True) == (False, "DENIED_CAMEL_EXFILTRATION")

    mem = BitemporalTetherMemory()
    mem.commit_node(BitemporalClaimNode("root_bad", "poison", "2026-01-01", stratum=0, voi_drift=0.01))
    mem.commit_node(BitemporalClaimNode("child_weak", "derived", "2026-01-02", parents=("root_bad",), independent_sources=1, stratum=2, voi_drift=0.35))
    mem.commit_node(BitemporalClaimNode("child_strong", "corroborated", "2026-01-02", parents=("root_bad",), independent_sources=2, stratum=1, voi_drift=0.02))
    assert mem.select_errand_revalidations() == ["child_weak"]
    revoked = mem.provenance_cascading_rollback("root_bad")
    assert "root_bad" in revoked and "child_weak" in revoked and "child_strong" not in revoked
    assert mem.read_with_tether_check("child_weak")[0] is False

    rls = SupabaseDeepRLSAndSecurityDefinerProver.audit_deep_rls(SUPABASE_OMNISCIENT_SQL)
    assert rls.deep_rls_zero_trust_proven is True and rls.violations == []


def test_8_cockpit_api_cli_autonomic_hygiene_supply_chain_and_repo_strictly_under_3mb(tmp_path: Path) -> None:
    from aleph_core.autonomous.autonomic_os import run_autonomic_pulse
    from aleph_core.omniscient.research_security import check_supply_chain_hygiene
    from aleph_core.remote.jarvis_cockpit_api import create_cockpit_app
    from aleph_core.remote.mcp_asgi import REMOTE_SOVEREIGN_SCOPES
    from aleph_core.security.immutable_boundary import IMMUTABLE_LAYER0_RELPATHS

    async def _probe_api() -> None:
        old_env = os.environ.get("ALEPH_OMNISCIENT_DIR")
        omn_tmp = Path(os.path.join(str(tmp_path), "omn"))
        os.environ["ALEPH_OMNISCIENT_DIR"] = str(omn_tmp)
        can_dir = Path(os.path.join(str(omn_tmp), "canaries"))
        can_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(os.path.join(str(Path.home()), ".aleph", "omniscient", "canaries", "canary_kronos01_v4.json"), os.path.join(str(can_dir), "canary_kronos01_v4.json"))
        try:
            app = create_cockpit_app(str(REPO_ROOT), cockpit_token="tok-r21-test")
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
                r1 = await client.get("/api/omniscient/status")
                assert r1.status_code == 200 and r1.json()["supply_chain"]["clean"] is True
                r2 = await client.get("/api/taste/next-pair?context=AVANT_GARDE_SOTY")
                assert r2.status_code == 200 and len(r2.json()["dpp_orthogonal_3"]) == 3
                r3_unauth = await client.post("/api/taste/click", json={"choice": 0})
                assert r3_unauth.status_code == 401
                r3_ok = await client.post("/api/taste/click", headers={"X-Aleph-Cockpit-Token": "tok-r21-test"}, json={"choice": 0, "context": "AVANT_GARDE_SOTY"})
                assert r3_ok.status_code == 200 and r3_ok.json()["posterior"]["click_count"] == 1
                r4 = await client.get("/api/goodhart/status")
                assert r4.status_code == 200 and r4.json()["passed"] is True
        finally:
            if old_env is None:
                os.environ.pop("ALEPH_OMNISCIENT_DIR", None)
            else:
                os.environ["ALEPH_OMNISCIENT_DIR"] = old_env

    asyncio.run(_probe_api())

    cli = os.path.join(str(REPO_ROOT), "aleph_cli.py")
    for args in (["omniscient", "status"], ["omniscient", "audit-canaries"], ["omniscient", "supply-chain-check"]):
        p = subprocess.run([sys.executable, "-B", cli, *args], cwd=str(REPO_ROOT), capture_output=True, text=True, timeout=30, shell=False)
        assert p.returncode == 0, f"{args}: {p.stderr}"

    mini_root = Path(os.path.join(str(tmp_path), "mini_sk"))
    mini_sk = Path(os.path.join(str(mini_root), "one"))
    mini_sk.mkdir(parents=True, exist_ok=True)
    Path(os.path.join(str(mini_sk), "SKILL.md")).write_text("---\nname: one\ndescription: clean\n---\nOK\n", encoding="utf-8")
    pulse = run_autonomic_pulse(str(REPO_ROOT), sync_cloud=False, notify=False, prune_runtime=False, skills_dir=str(mini_root))
    assert pulse["omniscient_hygiene"]["clean"] is True
    assert check_supply_chain_hygiene()["clean"] is True

    repo_s = str(REPO_ROOT)
    req_txt = Path(os.path.join(repo_s, "requirements.txt")).read_text(encoding="utf-8").lower()
    assert "litellm" not in req_txt and "posthog" not in req_txt and "apca-w3" not in req_txt

    diff_out = subprocess.check_output(["git", "diff", "--name-only"], cwd=repo_s, text=True).splitlines()
    assert set(diff_out) & set(IMMUTABLE_LAYER0_RELPATHS) == set()

    tracked = [p for p in subprocess.check_output(["git", "ls-files"], cwd=repo_s, text=True).splitlines() if p]
    tracked_bytes = sum(os.path.getsize(os.path.join(repo_s, p)) for p in tracked if os.path.isfile(os.path.join(repo_s, p)))
    untracked_r21 = sum(
        os.path.getsize(os.path.join(repo_s, rel))
        for rel in ("aleph_core/omniscient/__init__.py", "aleph_core/omniscient/research_security.py", "aleph_core/omniscient/council_taste_goodhart.py", "aleph_core/tests/test_ronda21_omniscient_singularity.py")
        if os.path.isfile(os.path.join(repo_s, rel)) and rel not in set(tracked)
    )
    assert (tracked_bytes + untracked_r21) < 3_000_000
    assert len(REMOTE_SOVEREIGN_SCOPES) == 8
    skills_dir = os.path.join(str(Path.home()), ".gemini", "config", "skills")
    assert sum(1 for d in os.scandir(skills_dir) if d.is_dir() and os.path.isfile(os.path.join(d.path, "SKILL.md"))) == 27
    df_txt = Path(os.path.join(repo_s, "Dockerfile.mcp")).read_text(encoding="utf-8")
    assert "--read-only" in df_txt or 'ALEPH_RUNTIME_DIR="/tmp/aleph_runtime"' in df_txt
