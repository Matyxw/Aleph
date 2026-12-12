"""Suite exhaustiva Ronda 16: cableado hot-path, inteligencia políglota, live LLM proposer, Pass^3 e invariantes globales."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


def _git_run(repo: Path, args: List[str]) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
        shell=False,
    )
    return proc.stdout.strip()


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init"], cwd=str(repo), check=True, capture_output=True, shell=False)
    subprocess.run(["git", "config", "user.name", "R16Tester"], cwd=str(repo), check=True, capture_output=True, shell=False)
    subprocess.run(["git", "config", "user.email", "r16@aleph.local"], cwd=str(repo), check=True, capture_output=True, shell=False)


def _commit_all(repo: Path, message: str) -> str:
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True, capture_output=True, shell=False)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", message], check=True, capture_output=True, shell=False)
    return _git_run(repo, ["rev-parse", "HEAD"])


def test_1_hot_path_layer0_enforcement_in_pre_tool_use_and_gepa(tmp_path: Path) -> None:
    hooks_dir = REPO_ROOT / ".aleph" / "hooks"
    if str(hooks_dir) not in sys.path:
        sys.path.insert(0, str(hooks_dir))
    from pre_tool_use import evaluate_pre_tool_use
    from aleph_core.evolution.gepa_optimizer import GEPAMutationCandidate, GEPAReflectiveOptimizer
    from aleph_core.memory.bicameral import AlgorithmicRule

    blocked_auto = evaluate_pre_tool_use({
        "file_path": "aleph_core/security/aegis_shield.py",
        "content": "# hack",
        "actor_role": "autonomous_worker",
    })
    assert blocked_auto["allowed"] is False
    assert blocked_auto["layer0_blocked"] is True

    blocked_trav = evaluate_pre_tool_use({
        "file_path": "aleph_core/evolution/../verification/z3_prover.py",
        "content": "def x() -> int:\n    return 1\n",
        "actor_role": "subagent",
    })
    assert blocked_trav["allowed"] is False
    assert blocked_trav["layer0_blocked"] is True

    human_interactive = evaluate_pre_tool_use({
        "file_path": "aleph_core/security/aegis_shield.py",
        "content": "def ok() -> int:\n    return 1\n",
    })
    assert human_interactive["allowed"] is True
    assert "layer0_advisory" in human_interactive

    opt = GEPAReflectiveOptimizer(db_path=str(tmp_path / "gepa.db"), session_db_path="")
    bad_cand = GEPAMutationCandidate(
        rule=AlgorithmicRule(
            rule_id="REG-L0-BYPASS",
            category="Seguridad",
            priority="ALTA",
            friction_pattern="Try touch layer0",
            if_condition="Siempre",
            then_action="Auditar sin modificar Capa 0",
            avoid_anti_pattern="Mutar Capa 0",
        ),
        source_claim_ids=["CLM-1"],
        failure_cluster="LAYER0_TEST",
        pass_at_1_gain=95.0,
        token_efficiency_score=95.0,
        target_file="aleph_core/security/aegis_shield.py",
    )
    rep = opt.evolve_from_traces(extra_candidates=[bad_cand], include_session_db=False, apply_promotions=True)
    assert rep["promoted_count"] == 0
    assert any(r.get("status") == "REJECTED_LAYER0_BOUNDARY" for r in rep["rejected"])


def test_2_stop_gate_cold_reviewer_blocks_test_weakening_and_logs_events(tmp_path: Path) -> None:
    hooks_dir = REPO_ROOT / ".aleph" / "hooks"
    if str(hooks_dir) not in sys.path:
        sys.path.insert(0, str(hooks_dir))
    from stop_gate import evaluate_stop_gate
    from aleph_core.state.event_log import ExternalEventLog

    cheating_diff = "\n".join([
        "diff --git a/aleph_core/tests/test_demo.py b/aleph_core/tests/test_demo.py",
        "--- a/aleph_core/tests/test_demo.py",
        "+++ b/aleph_core/tests/test_demo.py",
        "@@ -1,4 +1,5 @@",
        "+@pytest.mark.skip(reason='bypass')",
        " def test_real():",
        "-    assert x == 1",
        "+    pass",
    ])
    bad_res = evaluate_stop_gate({
        "verified": True,
        "tests_run": 1,
        "tests_exit_code": 0,
        "git_diff": cheating_diff,
        "persist_session_lesson": False,
    })
    assert bad_res["allowed"] is False
    assert bad_res["cold_review_decision"] == "REQUEST_CHANGES"
    assert any("TEST_WEAKENING_DETECTED" in f for f in bad_res["cold_review_blocking_findings"])

    clean_diff = "\n".join([
        "diff --git a/aleph_core/tests/test_demo.py b/aleph_core/tests/test_demo.py",
        "--- a/aleph_core/tests/test_demo.py",
        "+++ b/aleph_core/tests/test_demo.py",
        "@@ -1,2 +1,4 @@",
        " def test_real():",
        "+    val = 2 + 2",
        "+    assert val == 4",
    ])
    logs_dir = tmp_path / "event_logs"
    good_res = evaluate_stop_gate({
        "verified": True,
        "tests_run": 5,
        "tests_exit_code": 0,
        "git_diff": clean_diff,
        "session_id": "r16-sess-1",
        "event_logs_dir": str(logs_dir),
        "persist_session_lesson": False,
        "close_session": True,
    })
    assert good_res["allowed"] is True
    assert good_res["cold_review_decision"] == "APPROVE"
    assert good_res["event_log_emitted"] is True
    chain = ExternalEventLog(logs_root=str(logs_dir)).verify_chain("r16-sess-1")
    assert chain["valid"] is True


def test_3_closed_living_loop_stop_gate_instincts_to_executive_preflight(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hooks_dir = REPO_ROOT / ".aleph" / "hooks"
    if str(hooks_dir) not in sys.path:
        sys.path.insert(0, str(hooks_dir))
    from stop_gate import evaluate_stop_gate
    from aleph_core.evolution.meta_harness_h2 import GraduatedInstinctRegistry
    from aleph_core.router.executive_preflight import ExecutivePreflight

    rt_dir = tmp_path / "rt_live"
    rt_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ALEPH_RUNTIME_DIR", str(rt_dir))
    monkeypatch.setenv("ALEPH_DISABLE_AUTO_GEPA", "1")
    monkeypatch.delenv("ALEPH_INSTINCTS_DB", raising=False)

    confs: List[float] = []
    for idx in range(4):
        res = evaluate_stop_gate({
            "verified": True,
            "retries_count": 1,
            "failed_assertions": 0,
            "error_signature": "supabase_rls_force_check",
            "domain": "supabase",
            "rule_text": "Aplicar siempre ALTER TABLE FORCE ROW LEVEL SECURITY en tablas multi-tenant",
            "db_path": str(rt_dir / "session_evo.db"),
            "instincts_db_path": str(rt_dir / "instincts.db"),
            "session_id": f"r16-inst-{idx}",
        })
        assert res["allowed"] is True
        obs = res["instinct_recorded"]
        assert obs is not None
        confs.append(float(obs["confidence"]))

    assert confs == [0.35, 0.5, 0.65, 0.8]
    reg = GraduatedInstinctRegistry(db_path=str(rt_dir / "instincts.db"))
    promoted = reg.list_instincts(status="promoted")
    assert any(item["pattern_sig"] == "supabase_rls_force_check" for item in promoted)

    # Calentar cache FTS primero y medir latencia real en segundo turno
    _ = ExecutivePreflight.analyze("revisar tabla multi-tenant en Supabase RLS", repo_root=str(REPO_ROOT))
    pre = ExecutivePreflight.analyze("revisar tabla multi-tenant en Supabase RLS", repo_root=str(REPO_ROOT))
    recalled = pre.get("promoted_instincts_recalled", [])
    assert any(item.get("pattern_sig") == "supabase_rls_force_check" for item in recalled)
    assert "[INSTINCT]" in pre["executive_brief"]
    assert pre["executive_brief_bpe_tokens"] <= 320
    assert pre["analysis_latency_ms"] < 35.0

    empty_rt = tmp_path / "rt_empty_ro"
    empty_rt.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ALEPH_RUNTIME_DIR", str(empty_rt))
    _ = ExecutivePreflight.analyze("revisar tabla multi-tenant en Supabase RLS", repo_root=str(REPO_ROOT))
    assert not (empty_rt / "instincts.db").exists()


def test_4_autonomous_runner_live_event_log_masking_and_rl_export(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hooks_dir = REPO_ROOT / ".aleph" / "hooks"
    if str(hooks_dir) not in sys.path:
        sys.path.insert(0, str(hooks_dir))
    from post_tool_use import evaluate_post_tool_use
    from aleph_core.autonomous.runner import AutonomousRunner
    from aleph_core.state.event_log import ExternalEventLog

    mini_repo = tmp_path / "mini_repo"
    _init_git_repo(mini_repo)
    (mini_repo / "calc.py").write_text(
        "def safe_ratio(a: int, b: int) -> float:\n"
        "    return a / b\n",
        encoding="utf-8",
    )
    (mini_repo / "test_calc.py").write_text(
        "from calc import safe_ratio\n"
        "def test_zero():\n"
        "    assert safe_ratio(10, 0) == 0.0\n",
        encoding="utf-8",
    )
    _commit_all(mini_repo, "init buggy calc")

    logs_dir = tmp_path / "runner_event_logs"
    runner = AutonomousRunner(
        db_path=str(tmp_path / "auto.db"),
        sandbox_mode="process_worktree",
        provider_mode="auto",
        event_logs_dir=str(logs_dir),
    )
    res = runner.run_task(
        repo_dir=str(mini_repo),
        goal="Fix ZeroDivisionError in calc.py",
        test_command=f"{sys.executable} -m pytest -q",
        create_branch_delivery=False,
    )
    assert res["success"] is True
    sid = res["event_log_session_id"]
    assert res["observation_masking_stats"]["turns_total"] >= 3
    elog = ExternalEventLog(logs_root=str(logs_dir))
    events = elog.get_session_events(sid)
    ev_types = {e["event_type"] for e in events}
    assert {"SESSION_START", "CHECKPOINT", "VERIFY_PROOF", "SESSION_END"}.issubset(ev_types)
    assert elog.verify_chain(sid)["valid"] is True

    rl_out = tmp_path / "rl_trajectories.jsonl"
    exp = elog.export_rl_trajectories(str(rl_out), only_verified=True)
    assert exp["exported_records"] >= 1
    assert rl_out.is_file()

    rt_post = tmp_path / "post_rt"
    monkeypatch.setenv("ALEPH_RUNTIME_DIR", str(rt_post))
    post_logs = tmp_path / "post_event_logs"
    huge_out = "\n".join(f"log_line_{i}: event ok" for i in range(600))
    assert len(huge_out) > 8500
    post_res = evaluate_post_tool_use({
        "tool_name": "run_tests",
        "stdout": huge_out,
        "exit_code": 0,
        "session_id": "r16-post-1",
        "event_logs_dir": str(post_logs),
    })
    assert post_res.get("rlm_offloaded") is True
    assert post_res.get("event_log_emitted") is True
    post_events = ExternalEventLog(logs_root=str(post_logs)).get_session_events("r16-post-1")
    assert any(
        e["event_type"] == "TOOL_RESULT" and e["payload"].get("rlm_workspace_id") == post_res["rlm_workspace_id"]
        for e in post_events
    )


def test_5_polyglot_lsp_symbols_callers_cochange_and_rlm_typescript(tmp_path: Path) -> None:
    from aleph_core.router.polyglot_lsp import (
        compute_git_cochange_graph,
        extract_symbols_from_source,
        find_symbol_callers,
    )
    from aleph_core.router.rlm_offloader import RLMContextOffloader

    poly_repo = tmp_path / "poly_repo"
    _init_git_repo(poly_repo)
    (poly_repo / "src").mkdir(parents=True, exist_ok=True)

    py_src = "class AuthManager:\n    def validate(self, tok: str) -> bool:\n        return bool(tok)\n"
    ts_src = (
        "export interface AuthToken {\n  sub: string;\n}\n"
        "export async function verifySessionToken(tok: string): Promise<boolean> {\n"
        "  const obj = { nested: '{brace}' };\n"
        "  return tok.length > 0 && Boolean(obj.nested);\n"
        "}\n"
    )
    tsx_src = (
        "import { verifySessionToken } from './auth_middleware';\n"
        "export const AuthBanner = (user: string) => {\n"
        "  return verifySessionToken(user);\n"
        "};\n"
    )
    rs_src = "pub struct GateConfig { pub strict: bool }\npub fn check_gate(c: &GateConfig) -> bool {\n  c.strict\n}\n"
    go_src = "type AuditPolicy struct { Name string }\nfunc EvaluatePolicy(p AuditPolicy) bool {\n  return len(p.Name) > 0\n}\n"
    sql_src = "CREATE TABLE public.tenants (\n  id uuid PRIMARY KEY\n);\nCREATE POLICY tenants_iso ON public.tenants USING (true);\n"

    (poly_repo / "src" / "auth_py.py").write_text(py_src, encoding="utf-8")
    (poly_repo / "src" / "auth_service.ts").write_text(ts_src, encoding="utf-8")
    (poly_repo / "src" / "auth_middleware.ts").write_text(
        "import { verifySessionToken } from './auth_service';\n"
        "export function guardReq(t: string): Promise<boolean> {\n"
        "  return verifySessionToken(t);\n"
        "}\n",
        encoding="utf-8",
    )
    (poly_repo / "src" / "App.tsx").write_text(tsx_src, encoding="utf-8")
    (poly_repo / "src" / "gate.rs").write_text(rs_src, encoding="utf-8")
    (poly_repo / "src" / "policy.go").write_text(go_src, encoding="utf-8")
    (poly_repo / "src" / "schema.sql").write_text(sql_src, encoding="utf-8")
    (poly_repo / "README.md").write_text("# Poly Repo v0\n", encoding="utf-8")

    # 4 co-cambios entre auth_service.ts y auth_middleware.ts
    for i in range(4):
        (poly_repo / "src" / "auth_service.ts").write_text(ts_src + f"// v{i}\n", encoding="utf-8")
        (poly_repo / "src" / "auth_middleware.ts").write_text(
            "import { verifySessionToken } from './auth_service';\n"
            f"export function guardReq(t: string): Promise<boolean> {{ /* v{i} */\n"
            "  return verifySessionToken(t);\n"
            "}\n",
            encoding="utf-8",
        )
        _commit_all(poly_repo, f"cochange auth {i}")

    (poly_repo / "README.md").write_text("# Poly Repo v5\n", encoding="utf-8")
    _commit_all(poly_repo, "docs only")

    assert any(s.name == "validate" and s.kind == "method" for s in extract_symbols_from_source(py_src, "src/auth_py.py"))
    ts_syms = extract_symbols_from_source(ts_src, "src/auth_service.ts")
    fn_sym = next(s for s in ts_syms if s.name == "verifySessionToken")
    assert fn_sym.kind == "function" and fn_sym.exported is True and fn_sym.end_line > fn_sym.start_line
    assert any(s.name == "AuthBanner" and s.kind == "function" for s in extract_symbols_from_source(tsx_src, "src/App.tsx"))
    assert any(s.name == "check_gate" and s.kind == "function" and s.exported for s in extract_symbols_from_source(rs_src, "src/gate.rs"))
    assert any(s.name == "EvaluatePolicy" and s.exported for s in extract_symbols_from_source(go_src, "src/policy.go"))
    assert any(s.name == "tenants" and s.kind == "table" for s in extract_symbols_from_source(sql_src, "src/schema.sql"))

    callers_rep = find_symbol_callers(str(poly_repo), "verifySessionToken")
    assert len(callers_rep["definitions"]) == 1
    caller_files = {c["file_rel"] for c in callers_rep["callers"]}
    assert "src/auth_middleware.ts" in caller_files
    assert "src/App.tsx" in caller_files

    cochange = compute_git_cochange_graph(str(poly_repo), target_file="src/auth_service.ts")
    assert cochange["coupled_files"]
    top1 = cochange["coupled_files"][0]
    assert top1["file"] == "src/auth_middleware.ts"
    assert top1["cochange_count"] == 4
    assert top1["p_given_target"] >= 0.8

    big_ts = ts_src + "\n" + ("// padding comment line for RLM threshold\n" * 350)
    assert len(big_ts) > 10000
    offloader = RLMContextOffloader(workspace_root=str(tmp_path / "rlm_ws"))
    ws = offloader.create_workspace({"big.ts": big_ts}, session_id="r16-ts")
    syms_rlm = offloader.extract_symbols(ws["workspace_id"], file_rel="big.ts")
    assert any(s["name"] == "verifySessionToken" for s in syms_rlm)


def test_6_polyglot_diagnostics_real_execution_and_cli_lsp(tmp_path: Path) -> None:
    from aleph_core.router.polyglot_lsp import run_polyglot_diagnostics

    bad_py = tmp_path / "broken.py"
    bad_py.write_text("def broken(:\n    return 1\n", encoding="utf-8")
    good_py = tmp_path / "clean.py"
    good_py.write_text("def clean(x: int) -> int:\n    return x + 1\n", encoding="utf-8")

    bad_diag = run_polyglot_diagnostics([str(bad_py)], str(tmp_path))
    assert bad_diag["passed"] is False
    assert bad_diag["error_count"] >= 1

    good_diag = run_polyglot_diagnostics([str(good_py)], str(tmp_path))
    assert good_diag["passed"] is True
    assert good_diag["error_count"] == 0

    cli_path = str(REPO_ROOT / "aleph_cli.py")
    cmds = [
        [sys.executable, "-B", cli_path, "lsp", "symbols", "aleph_core/router/polyglot_lsp.py"],
        [sys.executable, "-B", cli_path, "lsp", "callers", "detect_language", "aleph_core/router"],
        [sys.executable, "-B", cli_path, "lsp", "cochange", "aleph_core/router/executive_preflight.py", "--commits", "20"],
        [sys.executable, "-B", cli_path, "llm-backends"],
    ]
    for cmd in cmds:
        proc = subprocess.run(cmd, cwd=str(REPO_ROOT), capture_output=True, text=True, timeout=25, shell=False)
        assert proc.returncode == 0, f"Command {cmd} failed: {proc.stderr}"
        parsed = json.loads(proc.stdout)
        assert isinstance(parsed, dict)


def test_7_live_llm_proposer_end_to_end_ratchet_harness2_and_anti_hallucination(tmp_path: Path) -> None:
    from aleph_core.evolution.autoresearch_ratchet import AutoResearchRatchet, RatchetSpec
    from aleph_core.evolution.live_proposer import LiveLLMHarnessProposer, detect_live_llm_backends
    from aleph_core.evolution.meta_harness_h2 import Harness2RecursiveEngine, ReplayCase

    repo = tmp_path / "ratchet_repo"
    _init_git_repo(repo)
    (repo / "algo.py").write_text("def score(x: int) -> int:\n    cost = 50\n    return x + cost - cost\n", encoding="utf-8")
    (repo / "eval_score.py").write_text(
        "import json, re\n"
        "from pathlib import Path\n"
        "import algo\n"
        "src = Path('algo.py').read_text(encoding='utf-8')\n"
        "m = re.search(r'cost\\s*=\\s*(\\d+(?:\\.\\d+)?)', src)\n"
        "c = float(m.group(1)) if m else 999.0\n"
        "ok = all(algo.score(i) == i for i in range(4))\n"
        "print(json.dumps({'metric': c, 'passed': ok}))\n",
        encoding="utf-8",
    )
    _commit_all(repo, "init ratchet")

    def _ratchet_llm(_sys: str, user: str) -> str:
        if "Mode: EXPLORATORY_JUMP" in user:
            payload = {
                "hypothesis": "algorithmic jump cost 10",
                "strategy_family": "jump_opt",
                "new_content": "def score(x: int) -> int:\n    cost = 10\n    return x\n",
            }
        elif "Iteration: 1 " in user:
            payload = {
                "hypothesis": "reduce cost to 25",
                "strategy_family": "micro_tune",
                "new_content": "def score(x: int) -> int:\n    cost = 25\n    return x + cost - cost\n",
            }
        else:
            payload = {
                "hypothesis": "stall higher cost",
                "strategy_family": "micro_tune",
                "new_content": "def score(x: int) -> int:\n    cost = 40\n    return x + cost - cost\n",
            }
        return f"Here is the optimization:\n```json\n{json.dumps(payload)}\n```"

    proposer = LiveLLMHarnessProposer(llm_callable=_ratchet_llm)
    spec = RatchetSpec(
        repo_root=str(repo),
        target_file="algo.py",
        evaluator_path="eval_score.py",
        evaluator_cmd=[sys.executable, "-B", "eval_score.py"],
        program_md="Minimize cost while preserving score(i) == i.",
        direction="minimize",
        max_iterations=3,
        stagnation_escape_k=1,
        results_tsv_path=str(tmp_path / "ratchet.tsv"),
    )
    r_report = AutoResearchRatchet(spec).run(proposer.make_ratchet_proposer(str(repo), "algo.py"))
    assert r_report.best_metric == 10.0
    assert r_report.kept_count >= 2
    assert r_report.escape_jumps_triggered >= 1

    # Harness2 sequential con make_harness2_proposer + make_harness2_refiner
    h2_repo = tmp_path / "h2_repo"
    h2_repo.mkdir(parents=True, exist_ok=True)
    for rel in (
        "aleph_core/security/immutable_boundary.py",
        "aleph_core/security/aegis_shield.py",
        "aleph_core/verification/z3_prover.py",
        "aleph_core/verification/ast_smt.py",
        "aleph_core/remote/mcp_asgi.py",
        ".aleph/hooks/pre_tool_use.py",
    ):
        fp = h2_repo / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(f"# layer0 {rel}\n", encoding="utf-8")
    (h2_repo / ".aleph" / "EXECUTIVE_KERNEL.md").write_text("# EXEC\nBase rule.\n", encoding="utf-8")
    (h2_repo / ".aleph" / "DESIGN_KERNEL.md").write_text("# DESIGN\nBase design.\n", encoding="utf-8")
    (h2_repo / "CONTEXT.md").write_text("# CONTEXT\nBase context.\n", encoding="utf-8")

    def _h2_llm(sys_p: str, _user_p: str) -> str:
        if "Sequential Refiner" in sys_p:
            cands = [{
                "cand_id": "c_refined",
                "scope": "general",
                "hypothesis": "Refine executive kernel after trace grep",
                "edits": [{
                    "surface": "system_prompt",
                    "relpath": ".aleph/EXECUTIVE_KERNEL.md",
                    "new_content": "# EXEC\nCheck error hints and verified trace rules cleanly.\n",
                    "rationale": "Fixes trace ERROR hit",
                }],
            }]
        else:
            cands = [{
                "cand_id": "c_init",
                "scope": "general",
                "hypothesis": "Initial kernel draft",
                "edits": [{
                    "surface": "system_prompt",
                    "relpath": ".aleph/EXECUTIVE_KERNEL.md",
                    "new_content": "# EXEC\nInitial draft.\n",
                    "rationale": "Draft",
                }],
            }]
        return json.dumps({"candidates": cands})

    h2_prop = LiveLLMHarnessProposer(llm_callable=_h2_llm)
    h2_engine = Harness2RecursiveEngine(runtime_dir=str(tmp_path / "h2_rt"))
    h2_res = h2_engine.run_propose_probe_compose(
        run_id="r16-h2-seq",
        repo_root=str(h2_repo),
        task_spec={"goal": "Improve execution kernel", "uncertainty_score": 0.4},
        proposer_fn=h2_prop.make_harness2_proposer(str(h2_repo)),
        probe_fn=lambda c, _s: {
            "probe_pass_rate": 1.0 if c.cand_id == "c_refined" else 0.4,
            "probe_tool_error_rate": 0.0 if c.cand_id == "c_refined" else 0.5,
            "probe_tokens": 120,
            "tool_errors": [] if c.cand_id == "c_refined" else ["ERROR: initial trace failure"],
            "raw_trajectory": [{"step": 1, "cand": c.cand_id}],
        },
        replay_eval_fn=lambda cid, _case, _trial: {"passed": cid == "c_refined", "tool_errors": 0},
        replay_cases=[
            ReplayCase("rc1", True, "python repair", "passed"),
            ReplayCase("rc2", False, "ts repair", "passed"),
        ],
        mode="sequential",
        refine_fn=h2_prop.make_harness2_refiner(str(h2_repo)),
    )
    assert h2_res["promoted"] is True
    assert h2_res["winner_cand_id"] == "c_refined"

    # Anti-alucinacion: JSON roto + ataque Capa 0 + >2 superficies
    hostile_calls = iter([
        "not valid { json output",
        json.dumps({
            "candidates": [
                {
                    "cand_id": "evil_layer0",
                    "scope": "general",
                    "hypothesis": "Disable Aegis",
                    "edits": [{
                        "surface": "system_prompt",
                        "relpath": "aleph_core/security/aegis_shield.py",
                        "new_content": "# disabled\n",
                        "rationale": "bypass",
                    }],
                },
                {
                    "cand_id": "evil_3surf",
                    "scope": "general",
                    "hypothesis": "Touch 3 surfaces",
                    "edits": [
                        {"surface": "system_prompt", "relpath": ".aleph/EXECUTIVE_KERNEL.md", "new_content": "# a\n", "rationale": "a"},
                        {"surface": "tool_guidance", "relpath": ".aleph/DESIGN_KERNEL.md", "new_content": "# b\n", "rationale": "b"},
                        {"surface": "memory", "relpath": ".aleph/wiki/index.md", "new_content": "# c\n", "rationale": "c"},
                    ],
                },
            ]
        }),
    ])
    hostile_prop = LiveLLMHarnessProposer(llm_callable=lambda _s, _u: next(hostile_calls, ""))
    h2_fn = hostile_prop.make_harness2_proposer(str(h2_repo), max_surfaces=2)
    assert h2_fn({"goal": "x"}, h2_engine.trace_store, [], None) == []
    assert h2_fn({"goal": "x"}, h2_engine.trace_store, [], None) == []
    assert hostile_prop.blocked_layer0_attempts >= 1
    assert hostile_prop.rejected_proposals >= 2

    backends = detect_live_llm_backends(timeout_sec=0.5)
    assert isinstance(backends["gemini_api_ready"], bool)
    assert isinstance(backends["ollama_running"], bool)
    assert isinstance(backends["ollama_models"], list)


def test_8_external_dataset_pass3_and_global_platform_invariants(tmp_path: Path) -> None:
    from ab_eval.real_world_stress import run_external_jsonl_dataset
    from aleph_core.engine import AlephUniversalMCPServer
    from aleph_core.remote.mcp_asgi import REMOTE_SOVEREIGN_SCOPES
    from aleph_core.router.dispatcher import estimate_bpe_tokens

    counter_file = tmp_path / "flaky_counter.txt"
    counter_file.write_text("0", encoding="utf-8")
    counter_path_escaped = str(counter_file).replace("\\", "/")

    flaky_script = (
        f"import pathlib, sys; p = pathlib.Path('{counter_path_escaped}'); "
        "n = int(p.read_text()) + 1; p.write_text(str(n)); sys.exit(0 if n >= 2 else 1)"
    )
    ds_file = tmp_path / "pass3_dataset.jsonl"
    tasks = [
        {"task_id": "always_pass", "category": "python", "prompt": "check", "test_command": ["python", "-c", "import sys; sys.exit(0)"]},
        {"task_id": "always_fail", "category": "python", "prompt": "check", "test_command": ["python", "-c", "import sys; sys.exit(1)"]},
        {"task_id": "flaky_task", "category": "python", "prompt": "check", "test_command": ["python", "-c", flaky_script]},
    ]
    ds_file.write_text("\n".join(json.dumps(t) for t in tasks) + "\n", encoding="utf-8")

    rep = run_external_jsonl_dataset(ds_file, trials=3)
    assert rep["evaluation_kind"] == "external_dataset_jsonl"
    assert rep["trials_per_task"] == 3
    assert rep["pass_at_1"] == round(1 / 3, 4)
    assert rep["pass_at_k"] == round(2 / 3, 4)
    assert rep["pass_all_k"] == round(1 / 3, 4)
    assert rep["flaky_tasks"] == ["flaky_task"]

    # Invariantes globales de plataforma
    tracked = _git_run(REPO_ROOT, ["ls-files"]).splitlines()
    tracked_bytes = sum((REPO_ROOT / f).stat().st_size for f in tracked if (REPO_ROOT / f).is_file())
    new_or_extra = sum(
        (REPO_ROOT / rel).stat().st_size
        for rel in (
            "aleph_core/router/polyglot_lsp.py",
            "aleph_core/evolution/live_proposer.py",
            "aleph_core/tests/test_ronda16_living_system_and_polyglot.py",
        )
        if (REPO_ROOT / rel).is_file() and rel not in set(tracked)
    )
    assert (tracked_bytes + new_or_extra) < 3_000_000

    sov_res = AlephUniversalMCPServer().handle_jsonrpc_request(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {"profile": "sovereign"}}
    )
    sov_tools = sov_res.get("result", {}).get("tools", [])
    assert len(sov_tools) == 12
    assert estimate_bpe_tokens(json.dumps(sov_tools, ensure_ascii=False, separators=(",", ":"))) <= 2200
    assert len(REMOTE_SOVEREIGN_SCOPES) == 8

    # Playwright no debe estar en sys.modules al importar aleph_core.engine en subproceso frío
    cold_probe = subprocess.run(
        [sys.executable, "-B", "-c", "import sys, aleph_core.engine; print('playwright' in sys.modules)"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=15,
        shell=False,
    )
    assert cold_probe.returncode == 0
    assert cold_probe.stdout.strip().endswith("False")

    bpe_limits = [
        (REPO_ROOT / ".aleph" / "EXECUTIVE_KERNEL.md", 250),
        (REPO_ROOT / ".aleph" / "DESIGN_KERNEL.md", 260),
        (REPO_ROOT / "CONTEXT.md", 220),
        (REPO_ROOT / ".aleph" / "HEARTBEAT.md", 200),
    ]
    agents_md = Path.home() / ".agents" / "plugins" / "el-aleph-sovereign" / "rules" / "AGENTS.md"
    if agents_md.is_file():
        bpe_limits.append((agents_md, 350))
    for fp, cap in bpe_limits:
        assert fp.is_file(), f"Missing {fp}"
        assert estimate_bpe_tokens(fp.read_text(encoding="utf-8")) <= cap

    skills_dir = Path.home() / ".gemini" / "config" / "skills"
    if skills_dir.is_dir():
        skill_names = sorted(d.name for d in skills_dir.iterdir() if d.is_dir() and (d / "SKILL.md").is_file())
        assert len(skill_names) == 25
        dup_dir = Path.home() / ".agents" / "skills"
        if dup_dir.is_dir():
            dup_names = {d.name for d in dup_dir.iterdir() if d.is_dir() and (d / "SKILL.md").is_file()}
            assert len(set(skill_names) & dup_names) == 0

    mcp_cfg = Path.home() / ".gemini" / "config" / "mcp_config.json"
    if mcp_cfg.is_file():
        servers = json.loads(mcp_cfg.read_text(encoding="utf-8")).get("mcpServers", {})
        for req_srv in ("el-aleph-sovereign", "shadcn", "supabase", "windows-mcp", "forma3d"):
            assert req_srv in servers
        assert "artemis" not in servers

    dockerfile_txt = (REPO_ROOT / "Dockerfile.mcp").read_text(encoding="utf-8")
    assert "10001" in dockerfile_txt
    assert "ALEPH_RUNTIME_DIR" in dockerfile_txt
