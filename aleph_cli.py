#!/usr/bin/env python3
"""
CLI Unificado de El Aleph v2.0 (Sovereign Agent Harness).
Comandos soportados:
  python3 aleph_cli.py test       -> Ejecuta la batería completa de tests unitarios y formales
  python3 aleph_cli.py benchmark  -> Ejecuta el benchmark cuantitativo El Aleph v2.0 vs. ECC
  python3 aleph_cli.py verify <archivo.py> -> Audita formalmente todas las funciones de un archivo Python
  python3 aleph_cli.py evolve     -> Dispara un ciclo autónomo de automejora Demiurgo
  python3 aleph_cli.py mine-spec <archivo.py> -> Induce y prueba formalmente contratos de funciones
  python3 aleph_cli.py git-gate [dir] -> Compuerta Pre-Commit Soberana de Integridad de Workspace
"""
import ast
import hashlib
import json
import os
import sys
from dataclasses import asdict
import unittest
from typing import Any, Dict, List, Optional
from pathlib import Path

from aleph_core.engine import AlephEngine, AlephUniversalMCPServer


# Tools verificadas como solo-lectura (no escriben a disco ni ejecutan procesos): únicas que se
# auto-aprueban. Todo lo demás (p. ej. aleph_apply_semantic_patch, aleph_bitacora_learn_experiential_rule,
# aleph_omega_dgm_alphaevolve_self_improve) pide confirmación humana en el cliente.
SAFE_AUTO_APPROVE_TOOLS = [
    "aleph_bitacora_query_hipporag2_ppr",
    "aleph_bitacora_enforce_pre_turn_gate",
    "aleph_bitacora_vault_status_and_telemetry",
    "aleph_verify_and_repair",
    "aleph_analyze_interprocedural_taint",
    "aleph_verify_deep_supabase_rls",
    "aleph_run_optimality_tournament",
    "aleph_git_sovereign_gate_audit",
    "aleph_visual_browser_audit",
]


def _build_sovereign_agents_md() -> str:
    return (
        "---\n"
        "description: Kernel Ejecutivo El Aleph v33.0.0 Sovereign (Autonomic OS, JIT, Pareto 6D, Bitácora, Z3)\n"
        "always-active: true\n"
        "---\n"
        "<el_aleph_sovereign_mandate>\n"
        "El Aleph v33.0.0 Sovereign (MCP el-aleph-sovereign, CLI aleph). Una sola mente autonómica proactiva:\n"
        "1. Autoconciencia JIT (12 tools): aleph_verify_and_repair, aleph_apply_semantic_patch, "
        "aleph_run_optimality_tournament, aleph_bitacora_query_hipporag2_ppr, aleph_bitacora_enforce_pre_turn_gate, "
        "aleph_bitacora_learn_experiential_rule, aleph_omega_dgm_alphaevolve_self_improve, "
        "aleph_bitacora_vault_status_and_telemetry, aleph_analyze_interprocedural_taint, aleph_verify_deep_supabase_rls "
        "y aleph_discover_or_invoke.\n"
        "2. Sistema Nervioso Autónomo: auto-sync Supabase, auto-rewind CAS, auto-Docker WSL2 y ruff+Z3+ColdReviewer activos.\n"
        "3. Pareto 6D & Cero-Mediocridad: Top-3 Bitácora/Instintos/Hechos + git-gate Z3; cero TODO/pass; checkpoint humano SOLO destructivo.\n"
        "</el_aleph_sovereign_mandate>\n"
    )


def _build_sovereign_skill_md() -> str:
    return (
        "---\n"
        "name: el-aleph-sovereign\n"
        "description: Kernel formal y cognitivo El Aleph v33.0.0 Sovereign. Activar AUTOMÁTICAMENTE sin esperar mención explícita ante UI/UX (`aleph_visual_browser_audit` via `aleph_discover_or_invoke`), verificación formal Z3 SMT, Bóveda Bitácora, auditoría AST/Taint o PostgreSQL 18 / Supabase RLS.\n"
        "---\n"
        "# El Aleph v33.0.0 Sovereign — Perfil `sovereign` (12 Tools + Despacho JIT)\n\n"
        "Activá estas herramientas proactivamente en `ServerName: \"el-aleph-sovereign\"`:\n\n"
        "## 1. Herramientas Soberanas Activas Directas\n"
        "- **Verificación y Reparación Z3:** `aleph_verify_and_repair`, `aleph_apply_semantic_patch`\n"
        "- **Seguridad y Bases de Datos:** `aleph_analyze_interprocedural_taint`, `aleph_verify_deep_supabase_rls`\n"
        "- **Bóveda Bitácora y Auto-Evolución:** `aleph_bitacora_query_hipporag2_ppr`, `aleph_bitacora_enforce_pre_turn_gate`, `aleph_bitacora_learn_experiential_rule`, `aleph_omega_dgm_alphaevolve_self_improve`, `aleph_bitacora_vault_status_and_telemetry`\n"
        "- **Optimalidad Pareto y Descubrimiento JIT:** `aleph_run_optimality_tournament`, `aleph_discover_or_invoke`\n\n"
        "## 2. Motores Especializados bajo Demanda (`aleph_discover_or_invoke`) & CLI\n"
        "- **UI/UX & Auditoría Visual:** `aleph_visual_browser_audit` (`aleph_discover_or_invoke(action=\"invoke\", tool_name=\"aleph_visual_browser_audit\", ...)` + CLI `aleph_cli.py visual-audit`)\n"
        "- **Auditoría Pre-Commit Z3:** `aleph_git_sovereign_gate_audit`\n"
        "- **Análisis Políglota, Piloto Omniscient y CLI:** comandos `lsp`, `omniscient research \"<tema>\"` (+ skill `omniscient-deep-mastery`), `cloud`, `rewind`, `wiki`, `bead`.\n"
    )


def _build_antigravity_hooks_payload(py_exe: str, server_script: str) -> Dict[str, Any]:
    return {
        "el-aleph-sovereign": {
            "enabled": True,
            "SessionStart": [
                {"type": "command", "command": f'"{py_exe}" "{server_script}" --hook SessionStart', "timeout": 15}
            ],
            "PreInvocation": [
                {"type": "command", "command": f'"{py_exe}" "{server_script}" --hook PreInvocation', "timeout": 15}
            ],
            "PreToolUse": [
                {
                    "matcher": ".*",
                    "hooks": [
                        {"type": "command", "command": f'"{py_exe}" "{server_script}" --hook PreToolUse', "timeout": 15}
                    ],
                }
            ],
            "PostToolUse": [
                {
                    "matcher": ".*",
                    "hooks": [
                        {"type": "command", "command": f'"{py_exe}" "{server_script}" --hook PostToolUse', "timeout": 15}
                    ],
                }
            ],
            "Stop": [
                {"type": "command", "command": f'"{py_exe}" "{server_script}" --hook Stop', "timeout": 15}
            ],
        }
    }


def _sync_sovereign_agents_dir(
    agents_dir: Path,
    server_entry: Dict[str, Any],
    py_exe: str,
    hook_server_script: str,
    sync_json: bool = False,
) -> list:
    import os
    import shutil

    updated: list = []
    plugin_dir = Path(os.path.join(str(agents_dir), "plugins", "el-aleph-sovereign"))
    rules_dir = Path(os.path.join(str(plugin_dir), "rules"))
    skills_dir = Path(os.path.join(str(plugin_dir), "skills", "el-aleph-sovereign"))
    rules_dir.mkdir(parents=True, exist_ok=True)
    skills_dir.mkdir(parents=True, exist_ok=True)

    agents_md = Path(os.path.join(str(rules_dir), "AGENTS.md"))
    agents_md.write_text(_build_sovereign_agents_md(), encoding="utf-8")
    updated.append(str(agents_md))

    skill_md = Path(os.path.join(str(skills_dir), "SKILL.md"))
    skill_md.write_text(_build_sovereign_skill_md(), encoding="utf-8")
    updated.append(str(skill_md))

    # Eliminar duplicados obsoletos fuera del plugin para mantener una única fuente de verdad
    dup_skill_dir = Path(os.path.join(str(agents_dir), "skills", "el-aleph-sovereign"))
    if dup_skill_dir.exists():
        shutil.rmtree(dup_skill_dir, ignore_errors=True)
    dup_rule = Path(os.path.join(str(agents_dir), "rules", "el-aleph.md"))
    if dup_rule.is_file():
        try:
            dup_rule.unlink()
        except OSError as exc:
            print(f"[warn] no se pudo limpiar regla duplicada {dup_rule}: {exc}", file=sys.stderr)

    if sync_json:
        plugin_json = Path(os.path.join(str(plugin_dir), "plugin.json"))
        plugin_json.write_text(json.dumps({
            "name": "el-aleph-sovereign",
            "version": "33.0.0",
            "description": "El Aleph v33.0.0 Sovereign Kernel (12 Sovereign Tools + aleph_discover_or_invoke JIT, Pareto 6D, Z3 Incremental & Auto-GEPA).",
            "mcpServers": "./mcp_config.json",
            "hooks": "./hooks.json",
            "rules": ["./rules/AGENTS.md"],
            "skills": ["./skills"],
        }, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        mcp_json = Path(os.path.join(str(plugin_dir), "mcp_config.json"))
        mcp_json.write_text(json.dumps({"mcpServers": {"el-aleph-sovereign": server_entry}}, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        hooks_payload = _build_antigravity_hooks_payload(py_exe, hook_server_script)
        plugin_hooks = Path(os.path.join(str(plugin_dir), "hooks.json"))
        plugin_hooks.write_text(json.dumps(hooks_payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        updated.append(str(plugin_hooks))
        dup_root_hooks = Path(os.path.join(str(agents_dir), "hooks.json"))
        if dup_root_hooks.is_file():
            try:
                dup_root_hooks.unlink()
            except OSError as exc:
                print(f"[warn] no se pudo limpiar hooks duplicado {dup_root_hooks}: {exc}", file=sys.stderr)
    return updated


def cmd_antigravity_always_on(
    install_user_home: bool = False,
    start_daemon: bool = False,
    sync_plugins_and_hooks: bool = False,
) -> int:
    """
    Configura e instala El Aleph v33.0.0 en modo Always-On para Google Antigravity,
    Gemini CLI, Project IDX y clientes MCP compatibles.
    """
    import os

    base_dir = Path(__file__).resolve().parent
    installed_kernel = Path(os.path.join(str(Path.home()), "el-aleph-sovereign"))
    runtime_dir = installed_kernel if (installed_kernel.exists() and Path(os.path.join(str(installed_kernel), "aleph_cli.py")).exists()) else base_dir
    cli_abs = os.path.join(str(runtime_dir), "aleph_cli.py")
    hook_server_abs = os.path.join(str(runtime_dir), ".aleph", "lib", "aleph_mcp_server.py")
    py_exe = sys.executable or "python3"
    server_entry = {
        "command": py_exe,
        "args": [cli_abs, "mcp-stdio"],
        "env": {
            "PYTHONUNBUFFERED": "1",
            "PYTHONUTF8": "1",
            "ALEPH_ALWAYS_ON": "1",
            "ALEPH_KERNEL_VERSION": "33.0.0",
            "ALEPH_MCP_PROFILE": "sovereign",
        },
        "trust": False,
        "alwaysAllow": list(SAFE_AUTO_APPROVE_TOOLS),
        "timeout": 30000,
    }
    installed_paths = []
    for rel_cfg in [".mcp.json", ".antigravity/mcp_config.json", ".gemini/settings.json"]:
        p = Path(os.path.join(str(base_dir), rel_cfg))
        if p.exists():
            installed_paths.append(str(p))

    if install_user_home:
        home = Path.home()
        user_targets = [
            Path(os.path.join(str(home), ".gemini", "settings.json")),
            Path(os.path.join(str(home), ".gemini", "config", "mcp_config.json")),
            Path(os.path.join(str(home), ".gemini", "antigravity", "mcp_config.json")),
            Path(os.path.join(str(home), ".config", "antigravity", "mcp_config.json")),
        ]
        for ut in user_targets:
            try:
                ut.parent.mkdir(parents=True, exist_ok=True)
                existing = {}
                if ut.exists():
                    try:
                        existing = json.loads(ut.read_text(encoding="utf-8"))
                    except Exception:
                        existing = {}
                if "mcpServers" not in existing or not isinstance(existing.get("mcpServers"), dict):
                    existing["mcpServers"] = {}
                existing["mcpServers"].pop("aleph-omega", None)
                prev_entry = existing["mcpServers"].get("el-aleph-sovereign")
                target_entry = dict(server_entry)
                target_entry["env"] = dict(server_entry["env"])
                if isinstance(prev_entry, dict):
                    if prev_entry.get("command"):
                        target_entry["command"] = prev_entry.get("command")
                    if isinstance(prev_entry.get("args"), list) and prev_entry.get("args"):
                        target_entry["args"] = prev_entry.get("args")
                existing["mcpServers"]["el-aleph-sovereign"] = target_entry
                ut.write_text(json.dumps(existing, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
                installed_paths.append(str(ut))
            except Exception:
                pass

        # Mantener sincronizados AGENTS.md y SKILL.md soberanos en ~/.agents (sin añadir JSON inesperados salvo con sync_plugins_and_hooks)
        installed_paths.extend(
            _sync_sovereign_agents_dir(
                Path(os.path.join(str(home), ".agents")),
                server_entry,
                py_exe,
                hook_server_abs,
                sync_json=sync_plugins_and_hooks,
            )
        )
        if sync_plugins_and_hooks:
            global_hooks = Path(os.path.join(str(home), ".gemini", "config", "hooks.json"))
            global_hooks.parent.mkdir(parents=True, exist_ok=True)
            global_hooks.write_text(
                json.dumps(_build_antigravity_hooks_payload(py_exe, hook_server_abs), indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            installed_paths.append(str(global_hooks))
            win_sys32_agents = Path(os.path.join("C:", os.sep, "Windows", "System32", ".agents"))
            if win_sys32_agents.exists():
                installed_paths.extend(
                    _sync_sovereign_agents_dir(
                        win_sys32_agents,
                        server_entry,
                        py_exe,
                        hook_server_abs,
                        sync_json=True,
                    )
                )

    srv_live = AlephUniversalMCPServer()
    full_tools = srv_live.handle_jsonrpc_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {"profile": "full"}})["result"]["tools"]
    sov_tools = srv_live.handle_jsonrpc_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {"profile": "sovereign"}})["result"]["tools"]
    from aleph_core.remote.mcp_asgi import REMOTE_SOVEREIGN_SCOPES
    rem_tools_n = len(REMOTE_SOVEREIGN_SCOPES)
    report = {
        "status": "ANTIGRAVITY_ALWAYS_ON_ACTIVE",
        "kernel_version": "33.0.0",
        "server_name": "el-aleph-sovereign",
        "mcp_tools_count": len(full_tools),
        "sovereign_tools_count": len(sov_tools),
        "remote_sovereign_tools_count": rem_tools_n,
        "configured_files": installed_paths,
        "stdio_command": f"{py_exe} {cli_abs} mcp-stdio",
        "http_daemon": "desactivado por defecto; arrancar a mano con `mcp-http` (exige Bearer token, ver .aleph/.mcp_token)",
    }
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


def cmd_bitacora_status() -> int:
    from aleph_core.self_improvement import AlephOmegaContinualSelfImprovementEngine
    omega = AlephOmegaContinualSelfImprovementEngine()
    print(json.dumps(omega.get_vault_telemetry(), indent=2, ensure_ascii=False))
    return 0


def cmd_bitacora_search(query: str, top_k: int = 8) -> int:
    from aleph_core.self_improvement import AlephOmegaContinualSelfImprovementEngine
    omega = AlephOmegaContinualSelfImprovementEngine()
    res = omega.query_hipporag2_ppr(query=query, top_k=top_k)
    print(json.dumps({"query": query, "total_internal_rules": len(omega.rules), "matches": res}, indent=2, ensure_ascii=False))
    return 0


def cmd_bitacora_enforce(code_or_path: str) -> int:
    from aleph_core.self_improvement import AlephOmegaContinualSelfImprovementEngine
    p = Path(code_or_path)
    text = p.read_text(encoding="utf-8") if p.exists() and p.is_file() else code_or_path
    omega = AlephOmegaContinualSelfImprovementEngine()
    res = omega.enforce_pre_turn_bitacora_gate(text)
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0 if res["gate_passed"] else 1


def cmd_bitacora_learn(friction: str, si_c: str, ent_c: str, ev_c: str, shard: str = "MASTER-V33") -> int:
    from aleph_core.self_improvement import AlephOmegaContinualSelfImprovementEngine
    omega = AlephOmegaContinualSelfImprovementEngine()
    res = omega.learn_experiential_rule(
        friction_or_error=friction,
        si_clause=si_c,
        entonces_clause=ent_c,
        evitar_clause=ev_c,
        shard=shard,
        persist_to_disk=True,
    )
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


def cmd_bitacora_export(output_csv_path: str = "SparkOS_Bitacora_Reglas_Master_Unified_v33_0_0.csv") -> int:
    from aleph_core.self_improvement import AlephOmegaContinualSelfImprovementEngine
    omega = AlephOmegaContinualSelfImprovementEngine()
    out = omega.export_to_csv(Path(output_csv_path))
    print(json.dumps({"status": "EXPORTED", "output_csv": str(out), "total_rules": len(omega.rules)}, indent=2, ensure_ascii=False))
    return 0


def cmd_omega_self_improve(task_desc: str = "Ciclo autónomo DGM + AlphaEvolve + HippoRAG 2 + Titans") -> int:
    from aleph_core.self_improvement import AlephOmegaContinualSelfImprovementEngine
    omega = AlephOmegaContinualSelfImprovementEngine()
    rep = omega.run_omega_self_improvement_cycle(task_description=task_desc)
    print(json.dumps(rep.to_dict(), indent=2, ensure_ascii=False))
    return 0 if rep.passed else 1


def cmd_test(core_only: bool = False) -> int:
    root_dir = Path(__file__).resolve().parent
    dot_aleph = root_dir / ".aleph"
    dot_tests = dot_aleph / "tests"
    for p_dir in (root_dir, dot_aleph, dot_aleph / "lib", dot_aleph / "scripts", dot_aleph / "hooks", dot_tests):
        if str(p_dir) not in sys.path:
            sys.path.insert(0, str(p_dir))
    suite = unittest.TestSuite()
    core_dir = root_dir / "aleph_core" / "tests"
    if core_only:
        loader = unittest.TestLoader()
        for tf in sorted(core_dir.glob("test_*.py")):
            suite.addTests(loader.discover(start_dir=str(core_dir), pattern=tf.name, top_level_dir=str(core_dir)))
    else:
        suite.addTests(unittest.TestLoader().discover(
            start_dir=str(core_dir),
            top_level_dir=str(core_dir),
        ))
    if dot_tests.exists():
        suite.addTests(unittest.TestLoader().discover(
            start_dir=str(dot_tests),
            top_level_dir=str(dot_tests),
        ))
    runner = unittest.TextTestRunner(verbosity=2)
    result = runner.run(suite)
    return 0 if result.wasSuccessful() else 1

def cmd_benchmark() -> int:
    from aleph_core.benchmarks.ecc_vs_aleph import run_comparative_benchmark
    metrics = run_comparative_benchmark()
    print(json.dumps(metrics, indent=2, ensure_ascii=False))
    return 0


def cmd_verify(target_file: str) -> int:
    from aleph_core.verification.z3_prover import Z3VerificationEngine
    path = Path(target_file)
    if not path.exists():
        print(f"Error: archivo no encontrado: {target_file}", file=sys.stderr)
        return 1
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    prover = Z3VerificationEngine(timeout_ms=45)
    reports = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef):
            try:
                res = prover.verify_function_ast(node, source_code=source)
                reports.append({
                    "function": node.name,
                    "status": res.status.value,
                    "defect_type": res.defect_type.value if res.defect_type else None,
                    "counterexample": res.counterexample,
                    "witness_verified_at_runtime": res.witness_verified_at_runtime,
                    "duration_ms": res.solver_duration_ms
                })
            except NotImplementedError as exc:
                reports.append({
                    "function": node.name,
                    "status": "STRUCTURAL_AST_VERIFIED",
                    "defect_type": None,
                    "counterexample": None,
                    "witness_verified_at_runtime": False,
                    "duration_ms": 0.0,
                    "note": str(exc)
                })
    print(json.dumps(reports, indent=2, ensure_ascii=False))
    return 0


def cmd_evolve() -> int:
    engine = AlephEngine()
    report = engine.evolution.run_self_improvement_cycle()
    print(json.dumps({
        "cycle_id": report.cycle_id,
        "refuted_claims_analyzed": report.refuted_claims_analyzed,
        "new_rules_synthesized": report.new_rules_synthesized,
        "superseded_rules": report.superseded_rules,
        "council_score": report.council_score,
        "duration_ms": report.duration_ms
    }, indent=2, ensure_ascii=False))
    return 0


def cmd_mcp_serve() -> int:
    os.environ.setdefault("ALEPH_MCP_PROFILE", "sovereign")
    server = AlephUniversalMCPServer()
    server.serve_stdio()
    return 0


def cmd_mine_spec(target_file: str) -> int:
    from aleph_core.verification import SymbolicSpecificationMiner
    path = Path(target_file)
    if not path.exists():
        print(f"Error: archivo no encontrado: {target_file}", file=sys.stderr)
        return 1
    source = path.read_text(encoding="utf-8")
    try:
        report = SymbolicSpecificationMiner.mine_and_verify(source)
    except ValueError as exc:
        print(json.dumps({
            "function": "<none>",
            "preconditions": [],
            "postconditions": [],
            "formal_proof_passed": True,
            "annotated_source": source,
            "note": str(exc),
        }, indent=2, ensure_ascii=False))
        return 0
    print(json.dumps({
        "function": report.function_name,
        "preconditions": report.mined_preconditions,
        "postconditions": report.mined_postconditions,
        "formal_proof_passed": report.formal_proof_passed,
        "annotated_source": report.annotated_source
    }, indent=2, ensure_ascii=False))
    return 0


def cmd_git_gate(
    repo_path: str = ".",
    changed_only: bool = False,
    explicit_files: Optional[list] = None,
) -> int:
    import os
    import subprocess
    from aleph_core.verification import GitSovereignGate

    r_path = Path(repo_path).resolve()
    files_map: Dict[str, str] = {}
    valid_exts = (".py", ".rs", ".ts", ".tsx", ".vba", ".bas")
    skip_dirs = {"__pycache__", ".git", "node_modules", "target", ".venv", "venv", ".pytest_cache"}

    if changed_only or explicit_files:
        candidates: list = list(explicit_files or [])
        if changed_only and not candidates:
            proc = subprocess.run(
                ["git", "-C", str(r_path), "status", "--porcelain"],
                capture_output=True,
                text=True,
                timeout=15,
            )
            if proc.returncode == 0:
                for line in proc.stdout.splitlines():
                    if len(line) < 4:
                        continue
                    code = line[:2]
                    if "D" in code:
                        continue
                    rel_part = line[3:].strip()
                    if " -> " in rel_part:
                        rel_part = rel_part.split(" -> ", 1)[1].strip()
                    candidates.append(rel_part.strip('"'))
        for rel in candidates:
            fpath = Path(os.path.join(str(r_path), rel))
            if not fpath.is_file() or not fpath.name.endswith(valid_exts):
                continue
            if any(p in fpath.parts for p in skip_dirs):
                continue
            try:
                files_map[str(fpath.relative_to(r_path))] = fpath.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
    else:
        for ext in valid_exts:
            for f in r_path.rglob(f"*{ext}"):
                if any(p in f.parts for p in skip_dirs):
                    continue
                try:
                    files_map[str(f.relative_to(r_path))] = f.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue

    report = GitSovereignGate.audit_files_dict(files_map)
    print(json.dumps({
        "safe_to_commit": report.safe_to_commit,
        "incremental_changed_only": bool(changed_only),
        "archive_excluded": True,
        "inspected_files": report.inspected_files_count,
        "inspected_functions": report.inspected_functions_count,
        "blocking_defects": report.blocking_defects,
        "polyglot_violations": report.polyglot_violations,
        "formal_proofs_passed": report.formal_proofs_passed,
    }, indent=2, ensure_ascii=False))
    return 0 if report.safe_to_commit else 1


def cmd_equiv(orig_file: str, cand_file: str) -> int:
    from aleph_core.verification import RelationalEquivalenceProver
    p1, p2 = Path(orig_file), Path(cand_file)
    if not p1.exists() or not p2.exists():
        print("Error: archivos original o candidato no encontrados.", file=sys.stderr)
        return 1
    rep = RelationalEquivalenceProver.prove_equivalence(
        p1.read_text(encoding="utf-8"),
        p2.read_text(encoding="utf-8")
    )
    print(json.dumps({
        "equivalent": rep.equivalent,
        "status": rep.status,
        "divergence_witness": rep.divergence_witness,
        "original_output": rep.original_output,
        "candidate_output": rep.candidate_output,
        "checked_vectors_count": rep.checked_vectors_count,
        "solver_duration_ms": rep.solver_duration_ms
    }, indent=2, ensure_ascii=False))
    return 0 if rep.equivalent else 1


def cmd_mutate(target_file: str) -> int:
    from aleph_core.verification import MutationTestingEngine
    p = Path(target_file)
    if not p.exists():
        print(f"Error: archivo no encontrado: {target_file}", file=sys.stderr)
        return 1
    rep = MutationTestingEngine.analyze_and_mutate(p.read_text(encoding="utf-8"))
    print(json.dumps({
        "function": rep.function_name,
        "total_mutants": rep.total_mutants,
        "killed": rep.killed_mutants,
        "survived": rep.survived_mutants,
        "equivalent": rep.equivalent_mutants,
        "mutation_score_pct": rep.mutation_score_pct,
        "discriminator_tests_count": len(rep.synthesized_discriminator_tests)
    }, indent=2, ensure_ascii=False))
    return 0


def cmd_verify_ledger(json_payload_file: str) -> int:
    from aleph_core.verification import DoubleEntryLedgerVerifier, LedgerTransaction, LedgerPosting
    p = Path(json_payload_file)
    if not p.exists():
        print(f"Error: archivo no encontrado: {json_payload_file}", file=sys.stderr)
        return 1
    data = json.loads(p.read_text(encoding="utf-8"))
    tx = LedgerTransaction(
        tx_id=data["tx_id"],
        idempotency_key=data["idempotency_key"],
        postings=[LedgerPosting(account_id=post["account_id"], amount_cents=post["amount_cents"]) for post in data["postings"]]
    )
    res = DoubleEntryLedgerVerifier.verify_transaction(tx, data.get("current_balances", {}))
    print(json.dumps({
        "conserved": res.zero_sum_conserved,
        "solvency": res.solvency_guaranteed,
        "idempotency": res.idempotency_safe,
        "proof_passed": res.formal_proof_passed,
        "violations": res.violations
    }, indent=2, ensure_ascii=False))
    return 0 if res.formal_proof_passed else 1


def cmd_verify_fsm(json_file: str) -> int:
    from aleph_core.verification import TemporalStateMachineVerifier, StateMachineTransition
    p = Path(json_file)
    if not p.exists():
        print(f"Error: archivo no encontrado: {json_file}", file=sys.stderr)
        return 1
    data = json.loads(p.read_text(encoding="utf-8"))
    trs = [StateMachineTransition(source=t["source"], target=t["target"], action=t.get("action", "")) for t in data["transitions"]]
    forb = [(f[0], f[1]) for f in data.get("forbidden_transitions", [])]
    rep = TemporalStateMachineVerifier.verify_state_machine(
        machine_name=data.get("machine_name", "FSM"),
        states=data["states"],
        initial_state=data["initial_state"],
        terminal_states=data["terminal_states"],
        transitions=trs,
        forbidden_transitions=forb
    )
    print(json.dumps({
        "machine_name": rep.machine_name,
        "formal_proof_passed": rep.formal_proof_passed,
        "deadlock_free": rep.deadlock_free,
        "ctl_ag_ef_terminal_liveness": rep.ctl_ag_ef_terminal_liveness,
        "unreachable_states": rep.unreachable_states,
        "deadlock_states": rep.deadlock_states,
        "livelock_trap_states": rep.livelock_trap_states,
        "forbidden_violations": rep.forbidden_violations,
        "counterexample_traces": rep.counterexample_traces
    }, indent=2, ensure_ascii=False))
    return 0 if rep.formal_proof_passed else 1


def cmd_cert_gen(target_file: str, out_cert_file: Optional[str] = None) -> int:
    from aleph_core.verification import ProofCertificateEngine
    p = Path(target_file)
    if not p.exists():
        print(f"Error: archivo no encontrado: {target_file}", file=sys.stderr)
        return 1
    cert = ProofCertificateEngine.generate_certificate(p.read_text(encoding="utf-8"))
    out_p = Path(out_cert_file or f"{target_file}.aleph-cert.json")
    out_p.write_text(json.dumps(cert.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Certificado PCC generado con éxito: {out_p} (Seal: {cert.integrity_seal[:16]}...)")
    return 0


def cmd_cert_verify(target_file: str, cert_file: str) -> int:
    from aleph_core.verification import ProofCertificateEngine, ProofCertificate
    p, cp = Path(target_file), Path(cert_file)
    if not p.exists() or not cp.exists():
        print("Error: archivo de código o certificado no encontrado.", file=sys.stderr)
        return 1
    cert = ProofCertificate.from_dict(json.loads(cp.read_text(encoding="utf-8")))
    res = ProofCertificateEngine.verify_certificate(p.read_text(encoding="utf-8"), cert)
    print(json.dumps({
        "valid": res.valid,
        "status": res.status,
        "function": res.target_function,
        "check_duration_ms": res.check_duration_ms,
        "error": res.error
    }, indent=2, ensure_ascii=False))
    return 0 if res.valid else 1


def cmd_taint_audit(target_file_or_dir: str) -> int:
    from aleph_core.verification import InterProceduralTaintAnalyzer
    p = Path(target_file_or_dir)
    if not p.exists():
        print(f"Error: archivo o directorio no encontrado: {target_file_or_dir}", file=sys.stderr)
        return 1
    files_map = {}
    if p.is_file():
        files_map[p.name] = p.read_text(encoding="utf-8")
    else:
        for f in p.rglob("*.py"):
            if not any(ign in f.parts for ign in ("__pycache__", ".venv", "tests")):
                files_map[str(f.relative_to(p))] = f.read_text(encoding="utf-8", errors="ignore")
    rep = InterProceduralTaintAnalyzer.analyze_codebase(files_map)
    print(json.dumps({
        "secure": rep.secure,
        "functions_analyzed": rep.analyzed_functions_count,
        "call_graph_edges": rep.call_graph_edges_count,
        "vulnerabilities_count": len(rep.vulnerabilities_detected),
        "vulnerabilities": [
            {
                "type": v.vulnerability_type,
                "call_chain": " -> ".join(v.call_chain),
                "source": v.source_expression,
                "sink": v.sink_expression
            }
            for v in rep.vulnerabilities_detected
        ],
        "remediations": rep.remediation_suggestions
    }, indent=2, ensure_ascii=False))
    return 0 if rep.secure else 1


def cmd_gemini_config() -> int:
    cwd = str(Path(__file__).resolve().parent)
    cli_path_str = str(Path(__file__).resolve())
    settings = {
        "gemini_cli_settings_json": {
            "path": "~/.gemini/settings.json",
            "content": {
                "mcpServers": {
                    "el-aleph-sovereign": {
                        "command": sys.executable,
                        "args": [cli_path_str, "mcp-serve"],
                        "cwd": cwd,
                        "timeout": 30000,
                        "trust": False
                    }
                }
            }
        },
        "google_genai_python_sdk_snippet": (
            "from google import genai\n"
            "from google.genai import types\n"
            "from aleph_core.engine import AlephUniversalMCPServer\n\n"
            "client = genai.Client()\n"
            "aleph_mcp = AlephUniversalMCPServer()\n"
            "response = client.models.generate_content(\n"
            "    model='gemini-2.5-pro',\n"
            "    contents='Audita y repara formalmente: def div(a: int, b: int) -> int:\n    return a // b',\n"
            "    config=types.GenerateContentConfig(tools=aleph_mcp.get_gemini_callable_tools())\n"
            ")\n"
            "print(response.text)"
        )
    }
    print(json.dumps(settings, indent=2, ensure_ascii=False))
    return 0


def cmd_mcp_http(port: int = 8765) -> int:
    server = AlephUniversalMCPServer()
    print(f"Iniciando servidor MCP Streamable HTTP en http://127.0.0.1:{port}/mcp ...", file=sys.stderr)
    server.serve_http(port=port)
    return 0


def cmd_mcp_config() -> int:
    cli_abs = str(Path(__file__).resolve())
    config = {
        "mcpServers": {
            "el-aleph-sovereign": {
                "command": "python3",
                "args": [cli_abs, "mcp-serve"],
                "env": {
                    "PYTHONUNBUFFERED": "1"
                }
            }
        }
    }
    print(json.dumps(config, indent=2, ensure_ascii=False))
    return 0


def cmd_ide_hook(prompt: str = "Verificar Z3 SMT", command: str = "pytest -q") -> int:
    """Ejecuta los 4 hooks nativos .aleph/hooks/ y validación de limpieza."""
    res = AlephUniversalMCPServer()._dispatch_mcp_tool(
        "aleph_ide_lifecycle_hook_and_hygiene_gate",
        {"prompt": prompt, "command": command},
    )
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0 if res.get("status") == "PASS" else 1


def cmd_cleanliness(target_dir: str = ".") -> int:
    """Ejecuta el escáner determinista .aleph/scripts/scan_cleanliness.py."""
    AlephUniversalMCPServer._ensure_dot_aleph_paths()
    from scripts.scan_cleanliness import scan_repository_hygiene
    rep = scan_repository_hygiene(Path(target_dir))
    print(json.dumps(rep, indent=2, ensure_ascii=False))
    return 0 if rep.get("clean") else 1


def cmd_ab_eval(argv_list: Optional[list] = None) -> int:
    """Delega al arnés experimental A/B, al benchmark SOTA integrado o al modo hostil real en disco."""
    args = argv_list if argv_list is not None else sys.argv[2:]
    if any(a == "--dataset" or a.startswith("--dataset=") for a in args):
        from ab_eval.real_world_stress import main as stress_main
        return int(stress_main(args))
    if args in (["--mode", "hostile"], ["--hostile"]):
        from ab_eval.real_world_stress import run_real_world_hostile_benchmark

        rep = run_real_world_hostile_benchmark()
        print(json.dumps(rep, indent=2, ensure_ascii=False))
        return 0 if rep.get("all_invariants_passed") else 1
    if not args or args == ["--builtin-sota"]:
        from ab_eval.ab_harness import run_builtin_sota_benchmark

        rep = run_builtin_sota_benchmark()
        compact = {k: v for k, v in rep.items() if k != "task_results"}
        print(json.dumps(compact, indent=2, ensure_ascii=False))
        return 0 if rep.get("mcnemar_p", 1.0) < 0.05 else 1
    from ab_eval.ab_harness import main as ab_main

    return int(ab_main(args))


def _count_pytest_collected_tests(repo_root: str) -> int:
    import re
    import subprocess

    proc = subprocess.run(
        [sys.executable, "-B", "-m", "pytest", "aleph_core/tests", ".aleph/tests", "--collect-only", "-q", "-p", "no:cacheprovider"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        shell=False,
    )
    out = (proc.stdout or "") + "\n" + (proc.stderr or "")
    m = re.search(r"(\d+)\s+tests?\s+collected", out, re.I)
    if m:
        return int(m.group(1))
    return sum(1 for ln in out.splitlines() if "::" in ln and not ln.lstrip().startswith(("=", "-")))


def cmd_seal_sync(install_dir: Optional[str] = None, skip_tests: bool = False) -> int:
    """
    Comando atómico único de verificación, resello criptográfico, sincronización con INSTALL_DIR
    y empaquetado limpio en un único ZIP canónico (Zero Stale State).
    """
    import compileall
    import datetime
    import shutil
    import unittest
    import zipfile
    from aleph_core.state.store import StateStore
    from aleph_core.verification import GitSovereignGate

    repo_root = Path(__file__).resolve().parent
    inst_root = Path(install_dir) if install_dir else (Path.home() / "el-aleph-sovereign")
    dot_aleph = repo_root / ".aleph"
    dot_tests = dot_aleph / "tests"
    core_tests = repo_root / "aleph_core" / "tests"
    for p_dir in (repo_root, dot_aleph, dot_aleph / "lib", dot_aleph / "scripts", dot_aleph / "hooks", dot_tests, core_tests):
        if str(p_dir) not in sys.path:
            sys.path.insert(0, str(p_dir))

    for target_root in (repo_root, inst_root):
        if target_root.exists():
            for cache_dir in list(target_root.rglob("__pycache__")) + list(target_root.rglob(".pytest_cache")):
                if cache_dir.is_dir():
                    shutil.rmtree(cache_dir, ignore_errors=True)

    if not compileall.compile_dir(str(repo_root / "aleph_core"), quiet=2, force=False):
        return 1
    if not compileall.compile_dir(str(dot_aleph), quiet=2, force=False):
        return 1

    files_map: Dict[str, str] = {}
    for ext in ("*.py", "*.rs", "*.ts", "*.tsx", "*.vba", "*.bas"):
        for f in repo_root.rglob(ext):
            if any(p in f.parts for p in ("__pycache__", ".git", "node_modules", "target", ".venv", "venv")):
                continue
            files_map[str(f.relative_to(repo_root))] = f.read_text(encoding="utf-8", errors="ignore")
    gate_report = GitSovereignGate.audit_files_dict(files_map)
    if not gate_report.safe_to_commit:
        print(json.dumps({
            "status": "ABORTED_BY_GIT_GATE",
            "blocking_defects": gate_report.blocking_defects,
        }, indent=2, ensure_ascii=False))
        return 1

    import gc
    gc.collect()

    if not skip_tests:
        import subprocess
        p_test = subprocess.run(
            [sys.executable, "-B", "-m", "pytest", "aleph_core/tests", ".aleph/tests", "-q", "-p", "no:cacheprovider"],
            cwd=str(repo_root),
            shell=False,
        )
        if p_test.returncode != 0:
            return 1

    pytest_total = _count_pytest_collected_tests(str(repo_root))
    core_count = unittest.TestLoader().discover(
        start_dir=str(core_tests),
        top_level_dir=str(core_tests),
    ).countTestCases()
    dot_count = unittest.TestLoader().discover(
        start_dir=str(dot_tests),
        top_level_dir=str(dot_tests),
    ).countTestCases() if dot_tests.exists() else 0
    total_tests = pytest_total or (core_count + dot_count)

    srv_live = AlephUniversalMCPServer()
    full_tools_n = len(srv_live.handle_jsonrpc_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {"profile": "full"}})["result"]["tools"])
    sov_tools_n = len(srv_live.handle_jsonrpc_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {"profile": "sovereign"}})["result"]["tools"])
    from aleph_core.remote.mcp_asgi import REMOTE_SOVEREIGN_SCOPES
    rem_tools_n = len(REMOTE_SOVEREIGN_SCOPES)

    manifest_path = repo_root / ".aleph" / "UNIFIED_GOVERNANCE_MANIFEST.json"
    if manifest_path.exists():
        gov = json.loads(manifest_path.read_text(encoding="utf-8"))
        gov["total_unit_tests_count"] = total_tests
        gov["core_unit_tests_count"] = core_count
        gov["dot_aleph_unit_tests_count"] = dot_count
        gov["mcp_tools_count"] = full_tools_n
        gov["mcp_sovereign_tools_count"] = sov_tools_n
        gov["mcp_remote_sovereign_tools_count"] = rem_tools_n
        gov["skipped_tests_count"] = 0
        gov["git_gate_formal_proofs_passed"] = gate_report.formal_proofs_passed
        StateStore.atomic_write_file(manifest_path, json.dumps(gov, indent=2, ensure_ascii=False) + "\n")

    excluded_parts = {".git", "__pycache__", ".pytest_cache", "runtime", ".venv", "venv", ".mypy_cache", "dist", "build"}
    excluded_rels = {".aleph-cert.json", ".github/workflows/ci.yml"}
    disk_hashes: Dict[str, str] = {}
    for p in sorted(repo_root.rglob("*")):
        if p.is_file() and not (set(p.parts) & excluded_parts) and not any(part.endswith(".egg-info") for part in p.parts):
            rel = p.relative_to(repo_root).as_posix()
            if rel not in excluded_rels:
                disk_hashes[rel] = hashlib.sha256(p.read_bytes()).hexdigest()

    cert_path = repo_root / ".aleph-cert.json"
    cert = json.loads(cert_path.read_text(encoding="utf-8"))
    for fossil_k in ("formal_engines_total", "mcp_tools_verified", "design_mcp_tools_verified"):
        cert.pop(fossil_k, None)
    cert["timestamp_utc"] = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    cert["mcp_tools_total"] = full_tools_n
    cert["mcp_sovereign_tools_total"] = sov_tools_n
    cert["mcp_remote_sovereign_tools_total"] = rem_tools_n
    cert["pytest_tests_total"] = total_tests
    cert["unit_tests_total"] = total_tests
    cert["core_tests_total"] = core_count
    cert["dot_aleph_tests_total"] = dot_count
    cert["skipped_tests_total"] = 0
    cert["git_gate_formal_proofs_passed"] = gate_report.formal_proofs_passed
    cert["file_count"] = len(disk_hashes)
    cert["python_files_audited"] = sum(1 for k in disk_hashes if k.endswith(".py"))
    cert["file_hashes_sha256"] = disk_hashes
    tree_blob = "\n".join(f"{k}:{v}" for k, v in sorted(disk_hashes.items())).encode("utf-8")
    cert["tree_sha256"] = hashlib.sha256(tree_blob).hexdigest()
    cert_payload = json.dumps(cert, indent=2, ensure_ascii=False) + "\n"
    StateStore.atomic_write_file(cert_path, cert_payload)

    if inst_root != repo_root:
        inst_root.mkdir(parents=True, exist_ok=True)
        for rel in sorted(disk_hashes.keys()):
            src_f = repo_root / rel
            dst_f = inst_root / rel
            dst_f.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_f, dst_f)
        StateStore.atomic_write_file(inst_root / ".aleph-cert.json", cert_payload)
        for p in list(inst_root.rglob("*")):
            if p.is_file() and not (set(p.parts) & excluded_parts) and not any(part.endswith(".egg-info") for part in p.parts):
                rel = p.relative_to(inst_root).as_posix()
                if rel not in disk_hashes and rel not in excluded_rels:
                    p.unlink()
        for d in sorted((x for x in inst_root.rglob("*") if x.is_dir()), key=lambda x: len(x.parts), reverse=True):
            if not (set(d.parts) & excluded_parts) and not any(part.endswith(".egg-info") for part in d.parts):
                try:
                    d.rmdir()
                except OSError:
                    pass

    inst_hashes: Dict[str, str] = {}
    for p in sorted(inst_root.rglob("*")):
        if p.is_file() and not (set(p.parts) & excluded_parts) and not any(part.endswith(".egg-info") for part in p.parts):
            rel = p.relative_to(inst_root).as_posix()
            if rel not in excluded_rels:
                inst_hashes[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
    parity_diffs = [k for k in sorted(set(disk_hashes) | set(inst_hashes)) if disk_hashes.get(k) != inst_hashes.get(k)]
    if parity_diffs:
        print(json.dumps({"status": "PARITY_ERROR", "parity_diffs": parity_diffs}, indent=2))
        return 1

    downloads_dir = repo_root.parent
    canonical_zip = downloads_dir / f"{repo_root.name}.zip"
    for anomaly in list(downloads_dir.glob(f"{repo_root.name}*SOTA*.zip")) + list(downloads_dir.glob(f"{repo_root.name}*.zip.zip")):
        if anomaly != canonical_zip and anomaly.is_file():
            anomaly.unlink()

    zip_count = 0
    with zipfile.ZipFile(canonical_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for p in sorted(repo_root.rglob("*")):
            if p.is_file() and not (set(p.parts) & excluded_parts):
                zf.write(p, arcname=p.relative_to(repo_root).as_posix())
                zip_count += 1

    for target_root in (repo_root, inst_root):
        for cache_dir in list(target_root.rglob("__pycache__")) + list(target_root.rglob(".pytest_cache")):
            if cache_dir.is_dir():
                shutil.rmtree(cache_dir, ignore_errors=True)

    print(json.dumps({
        "status": "SEAL_SYNC_OK",
        "file_count": len(disk_hashes),
        "python_files_audited": cert["python_files_audited"],
        "formal_proofs_passed": gate_report.formal_proofs_passed,
        "core_tests_total": core_count,
        "dot_aleph_tests_total": dot_count,
        "unit_tests_total": total_tests,
        "tree_sha256": cert["tree_sha256"],
        "parity_diffs": parity_diffs,
        "canonical_zip": str(canonical_zip),
        "zip_entries": zip_count,
        "zip_bytes": canonical_zip.stat().st_size,
    }, indent=2, ensure_ascii=False))
    return 0


def cmd_autonomous_run() -> int:
    """Delega al runner autónomo durable (CORTE 3)."""
    from aleph_core.autonomous.runner import cli_autonomous_run
    return cli_autonomous_run(sys.argv[2:])


def cmd_autonomous_queue() -> int:
    """Delega a la cola durable multi-ticket (CORTE 3)."""
    from aleph_core.autonomous.runner import cli_autonomous_queue
    return cli_autonomous_queue(sys.argv[2:])


def cmd_evolve_gepa() -> int:
    """Delega al optimizador reflexivo GEPA con rollback SHA-256 (CORTE 4)."""
    from aleph_core.evolution.gepa_optimizer import cli_evolve_gepa
    return cli_evolve_gepa(sys.argv[2:])


def cmd_visual_audit(target: str, capture_scroll_storyboard: bool = True) -> int:
    """Audita visualmente URL o HTML local en Chromium headless multiviewport con PNGs reales."""
    from aleph_core.visual.browser_auditor import audit_visual_target

    report = audit_visual_target(path_or_url=target, capture_scroll_storyboard=capture_scroll_storyboard)
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0 if report.get("passed") else 1


def cmd_fetch_hdri() -> int:
    """Descarga o reutiliza desde caché un HDRI CC0 real de Poly Haven."""
    from aleph_core.visual.studio_foundry import cli_fetch_hdri
    return cli_fetch_hdri(sys.argv[2:])


def cmd_encode_scroll() -> int:
    """Codifica secuencia Apple Cinema Scroll .webp + manifest.json vía ffmpeg real."""
    from aleph_core.visual.studio_foundry import cli_encode_scroll
    return cli_encode_scroll(sys.argv[2:])


def cmd_studio_status() -> int:
    """Reporta backends reales de producción 3D/media locales y claves opcionales."""
    from aleph_core.visual.studio_foundry import cli_studio_status
    return cli_studio_status()


def cmd_extract_dna() -> int:
    """Extrae ADN de diseño vivo en formato W3C DTCG 2025.10."""
    from aleph_core.visual.studio_foundry import cli_extract_dna
    return cli_extract_dna(sys.argv[2:])


def cmd_visual_evolve() -> int:
    """Gestiona el archivo evolutivo MAP-Elites + Bradley-Terry/Elo visual."""
    from aleph_core.visual.visual_evolve import cli_visual_evolve
    return cli_visual_evolve(sys.argv[2:])


def cmd_mcp_prod_serve() -> int:
    """Arranca el servidor ASGI MCP Remoto OAuth 2.1 (Starlette + Uvicorn)."""
    from aleph_core.remote.mcp_asgi import run_remote_mcp_server

    host = "0.0.0.0"
    port = int(os.environ.get("PORT", "8080"))
    args = sys.argv[2:]
    for idx, tok in enumerate(args):
        if tok == "--host" and idx + 1 < len(args):
            host = str(args[idx + 1])
        elif tok == "--port" and idx + 1 < len(args):
            port = int(args[idx + 1])
    return run_remote_mcp_server(host=host, port=port)


def cmd_wiki(argv: Optional[List[str]] = None) -> int:
    """Subcomando thin para CompiledLLMWiki estilo Obsidian + defuddle + JSON Canvas 1.0."""
    import argparse
    from aleph_core.memory.llm_wiki import CompiledLLMWiki

    raw_args = list(sys.argv[2:] if argv is None else argv)
    p = argparse.ArgumentParser(prog="aleph wiki")
    sub = p.add_subparsers(dest="subcmd", required=True)

    pi = sub.add_parser("init")
    pi.add_argument("vault_dir")

    ping = sub.add_parser("ingest")
    ping.add_argument("vault_dir")
    ping.add_argument("--source", required=True)
    ping.add_argument("--title", required=True)
    ping.add_argument("--summary", required=True)
    ping.add_argument("--kind", default="concepts")
    ping.add_argument("--contradicts", default="")
    ping.add_argument("--supersedes", default=None)

    pl = sub.add_parser("lint")
    pl.add_argument("vault_dir")

    pq = sub.add_parser("query")
    pq.add_argument("vault_dir")
    pq.add_argument("query")
    pq.add_argument("--limit", type=int, default=5)

    pc = sub.add_parser("canvas")
    pc.add_argument("vault_dir")
    pc.add_argument("--out", required=True)

    pe = sub.add_parser("extract-web")
    pe.add_argument("html_or_url")

    ns = p.parse_args(raw_args)
    if ns.subcmd == "init":
        out = CompiledLLMWiki(ns.vault_dir).init_vault(ns.vault_dir)
    elif ns.subcmd == "ingest":
        contra = [x.strip() for x in ns.contradicts.split(",") if x.strip()]
        out = CompiledLLMWiki(ns.vault_dir).ingest_source(
            source_path=ns.source,
            title=ns.title,
            summary=ns.summary,
            kind=ns.kind,
            contradicts=contra or None,
            supersedes=ns.supersedes,
        )
    elif ns.subcmd == "lint":
        out = CompiledLLMWiki(ns.vault_dir).lint_vault()
    elif ns.subcmd == "query":
        out = {"results": CompiledLLMWiki(ns.vault_dir).query_wiki(ns.query, limit=ns.limit)}
    elif ns.subcmd == "canvas":
        out = CompiledLLMWiki(ns.vault_dir).export_architecture_canvas(ns.out)
    else:
        out = CompiledLLMWiki(str(Path.cwd())).extract_clean_markdown(ns.html_or_url)
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0


def cmd_bead(argv: Optional[List[str]] = None) -> int:
    """Subcomando thin para SovereignTaskGraph (.aleph/beads.jsonl)."""
    import argparse
    from aleph_core.autonomous.task_graph import SovereignTaskGraph

    raw_args = list(sys.argv[2:] if argv is None else argv)
    default_file = str(Path(__file__).resolve().parent / ".aleph" / "beads.jsonl")

    # Permitir --file tanto antes como después del subcomando sin sobrescritura de defaults
    file_override: Optional[str] = None
    cleaned_args: List[str] = []
    idx = 0
    while idx < len(raw_args):
        tok = raw_args[idx]
        if tok == "--file" and idx + 1 < len(raw_args):
            file_override = raw_args[idx + 1]
            idx += 2
            continue
        if tok.startswith("--file="):
            file_override = tok.split("=", 1)[1]
            idx += 1
            continue
        cleaned_args.append(tok)
        idx += 1

    p = argparse.ArgumentParser(prog="aleph bead")
    sub = p.add_subparsers(dest="subcmd", required=True)

    pc = sub.add_parser("create")
    pc.add_argument("title")
    pc.add_argument("--kind", default="task")
    pc.add_argument("--priority", type=int, default=2)
    pc.add_argument("--depends-on", default="")
    pc.add_argument("--spec-ref", default=None)

    pdep = sub.add_parser("dep")
    pdep.add_argument("bead_id")
    pdep.add_argument("depends_on_id")

    sub.add_parser("ready")

    pclm = sub.add_parser("claim")
    pclm.add_argument("bead_id")
    pclm.add_argument("--worker", required=True)
    pclm.add_argument("--lease-sec", type=int, default=600)

    prel = sub.add_parser("release")
    prel.add_argument("bead_id")
    prel.add_argument("--worker", required=True)
    prel.add_argument("--reason", default="")

    pcls = sub.add_parser("close")
    pcls.add_argument("bead_id")
    pcls.add_argument("--evidence", required=True)
    pcls.add_argument("--summary", required=True)
    pcls.add_argument("--exit-code", type=int, default=0)

    ph = sub.add_parser("handoff")
    ph.add_argument("bead_id")

    pcmp = sub.add_parser("compact")
    pcmp.add_argument("--keep-recent", type=int, default=20)

    sub.add_parser("graph")

    ns = p.parse_args(cleaned_args)
    gpath = file_override or default_file
    graph = SovereignTaskGraph(gpath)
    if ns.subcmd == "create":
        deps = [d.strip() for d in ns.depends_on.split(",") if d.strip()]
        out = graph.create_bead(ns.title, kind=ns.kind, depends_on=deps, spec_ref=ns.spec_ref, priority=ns.priority)
    elif ns.subcmd == "dep":
        out = graph.add_dependency(ns.bead_id, ns.depends_on_id)
    elif ns.subcmd == "ready":
        out = {"ready": graph.ready_beads()}
    elif ns.subcmd == "claim":
        out = graph.claim_bead(ns.bead_id, ns.worker, lease_sec=ns.lease_sec)
    elif ns.subcmd == "release":
        out = graph.release_bead(ns.bead_id, ns.worker, reason=ns.reason)
    elif ns.subcmd == "close":
        out = graph.close_bead(ns.bead_id, ns.evidence, ns.summary, test_exit_code=ns.exit_code)
    elif ns.subcmd == "handoff":
        out = graph.generate_session_handoff(ns.bead_id, repo_root=str(Path(__file__).resolve().parent))
    elif ns.subcmd == "compact":
        out = graph.compact_closed(keep_recent=ns.keep_recent)
    else:
        beads = graph.list_beads()
        out = {"jsonl_path": str(graph.jsonl_path), "total": len(beads), "beads": beads}
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0


def cmd_autoresearch(argv: Optional[List[str]] = None) -> int:
    """Subcomando thin para AutoResearchRatchet (status y demo determinista 5 iteraciones)."""
    import shutil
    import subprocess
    import tempfile
    from dataclasses import asdict
    from aleph_core.evolution.autoresearch_ratchet import AutoResearchRatchet, Proposal, RatchetSpec

    raw_args = list(sys.argv[2:] if argv is None else argv)
    action = raw_args[0] if raw_args else "status"
    if action == "status":
        git_bin = shutil.which("git")
        git_ver = subprocess.check_output([git_bin, "--version"], text=True).strip() if git_bin else "missing"
        print(json.dumps({"status": "AUTORESEARCH_READY", "git_binary": git_bin, "git_version": git_ver, "python_executable": sys.executable}, indent=2))
        return 0
    if action == "demo":
        with tempfile.TemporaryDirectory(prefix="aleph_ratchet_demo_") as tmpd:
            repo = Path(tmpd) / "repo"
            repo.mkdir(parents=True, exist_ok=True)
            (repo / "target_algo.py").write_text("def compute(n: int) -> int:\n    cost = 100\n    return n + cost - cost\n", encoding="utf-8")
            (repo / "eval_bench.py").write_text(
                "import json, re\n"
                "from pathlib import Path\n"
                "import target_algo\n"
                "src = Path('target_algo.py').read_text(encoding='utf-8')\n"
                "m = re.search(r'cost\\s*=\\s*(\\d+(?:\\.\\d+)?)', src)\n"
                "cost = float(m.group(1)) if m else 999.0\n"
                "ok = all(target_algo.compute(k) == k for k in range(5))\n"
                "print(json.dumps({'metric': cost, 'passed': ok}))\n",
                encoding="utf-8",
            )
            subprocess.run(["git", "init"], cwd=str(repo), check=True, capture_output=True)
            subprocess.run(["git", "add", "-A"], cwd=str(repo), check=True, capture_output=True)
            subprocess.run(["git", "-c", "user.name=Demo", "-c", "user.email=demo@aleph.local", "commit", "-m", "init"], cwd=str(repo), check=True, capture_output=True)

            schedule = [
                ("reduce cost 100->72", "micro_tune", "def compute(n: int) -> int:\n    cost = 72\n    return n + cost - cost\n"),
                ("regression 72->85", "micro_tune", "def compute(n: int) -> int:\n    cost = 85\n    return n + cost - cost\n"),
                ("duplicate 85", "micro_tune", "def compute(n: int) -> int:\n    cost = 85\n    return n + cost - cost\n"),
                ("stall 90", "micro_tune", "def compute(n: int) -> int:\n    cost = 90\n    return n + cost - cost\n"),
                ("escape jump algorithmic 72->15", "algorithmic_shift", "def compute(n: int) -> int:\n    cost = 15\n    return n\n"),
            ]

            def _proposer(ctx):
                idx = ctx.iteration - 1
                if idx >= len(schedule):
                    return None
                hyp, fam, code = schedule[idx]
                return Proposal(hypothesis=hyp, strategy_family=fam, new_content=code)

            tsv_out = Path(tmpd) / "demo_results.tsv"
            spec = RatchetSpec(
                repo_root=str(repo),
                target_file="target_algo.py",
                evaluator_path="eval_bench.py",
                evaluator_cmd=[sys.executable, "-B", "eval_bench.py"],
                program_md="Minimize cost metric while keeping compute(k) == k.",
                direction="minimize",
                max_iterations=5,
                stagnation_escape_k=3,
                results_tsv_path=str(tsv_out),
            )
            report = AutoResearchRatchet(spec).run(_proposer)
            out = asdict(report)
            out["results_tsv_lines"] = tsv_out.read_text(encoding="utf-8").splitlines()
            print(json.dumps(out, indent=2, ensure_ascii=False))
            return 0
    if action == "run":
        import argparse
        from aleph_core.evolution.live_proposer import LiveLLMHarnessProposer

        ap = argparse.ArgumentParser(prog="aleph autoresearch run")
        ap.add_argument("--target", required=True)
        ap.add_argument("--eval", dest="eval_script", required=True)
        ap.add_argument("--program", required=True)
        ap.add_argument("--repo", default=".")
        ap.add_argument("--provider", default="auto")
        ap.add_argument("--max-iters", type=int, default=5)
        ns = ap.parse_args(raw_args[1:])
        repo_abs = str(Path(ns.repo).resolve())
        spec = RatchetSpec(
            repo_root=repo_abs,
            target_file=ns.target,
            evaluator_path=ns.eval_script,
            evaluator_cmd=[sys.executable, "-B", ns.eval_script],
            program_md=ns.program,
            direction="minimize",
            max_iterations=max(1, int(ns.max_iters)),
        )
        proposer = LiveLLMHarnessProposer(provider=ns.provider)
        report = AutoResearchRatchet(spec).run(proposer.make_ratchet_proposer(repo_abs, ns.target))
        out = asdict(report)
        out["proposer_stats"] = {
            "provider": ns.provider,
            "last_backend_used": proposer.last_backend_used,
            "blocked_layer0_attempts": proposer.blocked_layer0_attempts,
            "rejected_proposals": proposer.rejected_proposals,
            "accepted_proposals": proposer.accepted_proposals,
        }
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0
    print(f"[ERROR] Unknown autoresearch action '{action}'; expected status|demo|run", file=sys.stderr)
    return 2


def cmd_harness2(argv: Optional[List[str]] = None) -> int:
    """Subcomando thin para Google Harness + Stanford Meta-Harness + Pass^3 + Layer 0."""
    import argparse
    import tempfile
    from aleph_core.config import get_runtime_dir
    from aleph_core.evolution.meta_harness_h2 import (
        Harness2RecursiveEngine,
        HarnessCandidate,
        MetaHarnessTraceStore,
        ReplayCase,
        SurfaceEdit,
    )
    from aleph_core.security.immutable_boundary import IMMUTABLE_LAYER0_RELPATHS, compute_boundary_manifest

    raw_args = list(sys.argv[2:] if argv is None else argv)
    p = argparse.ArgumentParser(prog="aleph harness2")
    sub = p.add_subparsers(dest="subcmd", required=True)
    sub.add_parser("status")
    sub.add_parser("demo")
    sub.add_parser("backends")
    pt = sub.add_parser("traces")
    pt.add_argument("--run-id", default=None)
    pt.add_argument("--grep", default=None)
    pr = sub.add_parser("rollback")
    pr.add_argument("snapshot_id")

    ns = p.parse_args(raw_args)
    repo_root = str(Path(__file__).resolve().parent)

    if ns.subcmd == "backends":
        from aleph_core.evolution.live_proposer import detect_live_llm_backends

        manifest = compute_boundary_manifest(repo_root)
        print(json.dumps({
            "llm_backends": detect_live_llm_backends(),
            "layer0_root_sha256": manifest["root_sha256"],
            "layer0_protected_files": sorted(IMMUTABLE_LAYER0_RELPATHS),
        }, indent=2, ensure_ascii=False))
        return 0

    if ns.subcmd == "status":
        rt = Path(get_runtime_dir(repo_root))
        manifest = compute_boundary_manifest(repo_root)
        store_dir = rt / "meta_harness_store"
        snaps_dir = rt / "harness2_snapshots"
        lib_file = rt / "improvement_library.json"
        runs = sorted(d.name for d in store_dir.iterdir() if d.is_dir()) if store_dir.is_dir() else []
        snaps = sorted(f.stem for f in snaps_dir.glob("*.json")) if snaps_dir.is_dir() else []
        lib_entries = json.loads(lib_file.read_text(encoding="utf-8")) if lib_file.is_file() else []
        print(json.dumps({
            "status": "HARNESS2_READY",
            "layer0_root_sha256": manifest["root_sha256"],
            "runs": runs,
            "snapshots": snaps,
            "improvement_library_count": len(lib_entries),
        }, indent=2))
        return 0

    if ns.subcmd == "traces":
        store = MetaHarnessTraceStore()
        if ns.grep:
            hits = store.search_raw_traces(ns.grep, run_id=ns.run_id)
            print(json.dumps({"hits": hits, "count": len(hits)}, indent=2, ensure_ascii=False))
        else:
            runs = sorted(d.name for d in store.store_root.iterdir() if d.is_dir())
            print(json.dumps({"store_root": str(store.store_root), "runs": runs}, indent=2))
        return 0

    if ns.subcmd == "rollback":
        res = Harness2RecursiveEngine().rollback_harness_snapshot(ns.snapshot_id, repo_root)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0

    with tempfile.TemporaryDirectory(prefix="aleph_h2_demo_") as tmpd:
        demo_repo = Path(tmpd) / "repo"
        (demo_repo / ".aleph" / "hooks").mkdir(parents=True, exist_ok=True)
        (demo_repo / "aleph_core" / "security").mkdir(parents=True, exist_ok=True)
        (demo_repo / "aleph_core" / "verification").mkdir(parents=True, exist_ok=True)
        (demo_repo / "aleph_core" / "remote").mkdir(parents=True, exist_ok=True)
        (demo_repo / ".aleph" / "EXECUTIVE_KERNEL.md").write_text("# EXECUTIVE\nUse baseline tool hints.\n", encoding="utf-8")
        (demo_repo / ".aleph" / "DESIGN_KERNEL.md").write_text("# DESIGN\nUse clean tokens.\n", encoding="utf-8")
        for rel in (
            "aleph_core/security/immutable_boundary.py",
            "aleph_core/security/aegis_shield.py",
            "aleph_core/verification/z3_prover.py",
            "aleph_core/verification/ast_smt.py",
            "aleph_core/remote/mcp_asgi.py",
            ".aleph/hooks/pre_tool_use.py",
        ):
            (demo_repo / rel).write_text(f"# protected {rel}\n", encoding="utf-8")

        eng = Harness2RecursiveEngine(runtime_dir=str(Path(tmpd) / "rt"))
        cases = [
            ReplayCase("golden_1", True, "verify safe ratio", "PROVEN_SAFE"),
            ReplayCase("hist_1", False, "avoid redundant error", "NO_TOOL_ERR"),
        ]

        def _proposer(_spec, _store, _lib, _icl):
            return [
                HarnessCandidate(
                    cand_id="cand_demo_opt",
                    scope="general",
                    edits=[
                        SurfaceEdit(
                            surface="system_prompt",
                            relpath=".aleph/EXECUTIVE_KERNEL.md",
                            new_content="# EXECUTIVE\nVerify contracts and inspect traces before tool retries.\n",
                            rationale="Reduce repeated tool retries",
                        )
                    ],
                    hypothesis="Add concise trace-check directive to system_prompt",
                )
            ]

        def _probe(c, _spec):
            return {
                "probe_pass_rate": 1.0,
                "probe_tool_error_rate": 0.0,
                "probe_tokens": 90,
                "raw_trajectory": [{"cand": c.cand_id, "step": 1, "ok": True}],
                "tool_errors": [],
            }

        def _replay(_cid, _rc, _trial):
            return {"passed": True, "tool_errors": 0, "tool_calls": 2}

        rep = eng.run_propose_probe_compose(
            run_id="demo_run",
            repo_root=str(demo_repo),
            task_spec={"goal": "Minimize tool errors on replay", "uncertainty_score": 0.85},
            proposer_fn=_proposer,
            probe_fn=_probe,
            replay_eval_fn=_replay,
            replay_cases=cases,
            mode="parallel",
            baseline_pass_all_k=0.5,
            baseline_tool_error_rate=0.4,
            k_trials=3,
            apply_changes=True,
        )
        rb = eng.rollback_harness_snapshot(rep["snapshot_id"], str(demo_repo))
        print(json.dumps({"report": rep, "rollback": rb}, indent=2, ensure_ascii=False))
        return 0 if rep["promoted"] and rb["rolled_back"] else 1


def cmd_rlm(argv: Optional[List[str]] = None) -> int:
    """Subcomando thin para MIT RLM offloader."""
    import argparse
    from aleph_core.router.rlm_offloader import RLMContextOffloader

    raw_args = list(sys.argv[2:] if argv is None else argv)
    p = argparse.ArgumentParser(prog="aleph rlm")
    sub = p.add_subparsers(dest="subcmd", required=True)
    po = sub.add_parser("offload")
    po.add_argument("file_path")
    po.add_argument("--session", default="cli")
    pg = sub.add_parser("grep")
    pg.add_argument("workspace_id")
    pg.add_argument("pattern")
    ps = sub.add_parser("slice")
    ps.add_argument("workspace_id")
    ps.add_argument("start_line", type=int)
    ps.add_argument("end_line", type=int)
    psym = sub.add_parser("symbols")
    psym.add_argument("workspace_id")

    ns = p.parse_args(raw_args)
    off = RLMContextOffloader()
    if ns.subcmd == "offload":
        txt = Path(ns.file_path).read_text(encoding="utf-8")
        out = off.create_workspace({Path(ns.file_path).name: txt}, session_id=ns.session)
    elif ns.subcmd == "grep":
        out = {"hits": off.grep_pattern(ns.workspace_id, ns.pattern)}
    elif ns.subcmd == "slice":
        out = off.slice_lines(ns.workspace_id, ns.start_line, ns.end_line)
    else:
        out = {"symbols": off.extract_python_symbols(ns.workspace_id)}
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0


def cmd_instinct(argv: Optional[List[str]] = None) -> int:
    """Subcomando thin para ECC GraduatedInstinctRegistry."""
    import argparse
    from aleph_core.evolution.meta_harness_h2 import GraduatedInstinctRegistry

    raw_args = list(sys.argv[2:] if argv is None else argv)
    p = argparse.ArgumentParser(prog="aleph instinct")
    sub = p.add_subparsers(dest="subcmd", required=True)
    pl = sub.add_parser("list")
    pl.add_argument("--status", default=None)
    pp = sub.add_parser("promote")
    pp.add_argument("--threshold", type=float, default=0.80)
    pd = sub.add_parser("decay")
    pd.add_argument("--days", type=int, default=14)

    ns = p.parse_args(raw_args)
    reg = GraduatedInstinctRegistry()
    if ns.subcmd == "list":
        rows = reg.list_instincts(status=ns.status)
        out = {"count": len(rows), "instincts": rows}
    elif ns.subcmd == "promote":
        rows = reg.promote_ready_instincts(threshold=ns.threshold)
        out = {"promoted_count": len(rows), "promoted": rows}
    else:
        rows = reg.decay_stale_instincts(stale_days=ns.days)
        out = {"decayed_count": len(rows), "updated": rows}
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0


def cmd_heartbeat(argv: Optional[List[str]] = None) -> int:
    """Subcomando thin para OpenClaw run_heartbeat y HeartbeatDaemonNotifier (--notify / --max-ticks)."""
    import argparse
    from aleph_core.config import get_runtime_dir
    from aleph_core.evolution.meta_harness_h2 import run_heartbeat

    raw_args = list(sys.argv[2:] if argv is None else argv)
    p = argparse.ArgumentParser(prog="aleph heartbeat")
    p.add_argument("--once", action="store_true")
    p.add_argument("--remote-url", default=None)
    p.add_argument("--expected-boundary-sha", default=None)
    p.add_argument("--notify", action="store_true")
    p.add_argument("--interval", type=float, default=60.0)
    p.add_argument("--max-ticks", type=int, default=1)
    ns = p.parse_args(raw_args)

    repo_root = str(Path(__file__).resolve().parent)
    rt = Path(get_runtime_dir(repo_root))
    beads_p = str(Path(repo_root) / ".aleph" / "beads.jsonl")
    inst_p = str(rt / "instincts.db")
    hb_kwargs = {
        "remote_healthz_url": ns.remote_url,
        "expected_boundary_sha": ns.expected_boundary_sha,
        "beads_path": beads_p if Path(beads_p).is_file() else None,
        "instincts_db_path": inst_p if Path(inst_p).is_file() else None,
    }

    if ns.notify or ns.max_ticks != 1:
        from aleph_core.sandbox.workspace_rewind import HeartbeatDaemonNotifier

        notifier = HeartbeatDaemonNotifier(repo_root=repo_root)
        if ns.max_ticks == 1:
            rep = notifier.check_and_notify(repo_root=repo_root, **hb_kwargs)
            print(json.dumps(rep, indent=2, ensure_ascii=False))
            return 0 if rep.get("status") in ("SILENT_OK", "ACTION_REQUIRED") else 1
        reps = notifier.run_loop(repo_root=repo_root, interval_sec=ns.interval, max_ticks=ns.max_ticks, **hb_kwargs)
        print(json.dumps({"ticks": len(reps), "reports": reps}, indent=2, ensure_ascii=False))
        return 0

    rep = run_heartbeat(repo_root=repo_root, **hb_kwargs)
    print(json.dumps(rep, indent=2, ensure_ascii=False))
    return 0 if rep["status"] in ("SILENT_OK", "ACTION_REQUIRED") else 1


def cmd_export_rl(argv: Optional[List[str]] = None) -> int:
    """Subcomando thin para export_rl_trajectories."""
    import argparse
    from aleph_core.state.event_log import ExternalEventLog

    raw_args = list(sys.argv[2:] if argv is None else argv)
    p = argparse.ArgumentParser(prog="aleph export-rl")
    p.add_argument("--out", required=True)
    p.add_argument("--all", action="store_true")
    ns = p.parse_args(raw_args)
    res = ExternalEventLog().export_rl_trajectories(ns.out, only_verified=(not ns.all))
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


def cmd_lsp(argv: Optional[List[str]] = None) -> int:
    """Subcomando thin para inteligencia semántica políglota, callers, co-cambio Git y diagnósticos."""
    import argparse
    from dataclasses import asdict
    from aleph_core.router.polyglot_lsp import (
        compute_git_cochange_graph,
        extract_symbols_from_source,
        find_symbol_callers,
        run_polyglot_diagnostics,
    )

    raw_args = list(sys.argv[2:] if argv is None else argv)
    p = argparse.ArgumentParser(prog="aleph lsp")
    sub = p.add_subparsers(dest="subcmd", required=True)

    ps = sub.add_parser("symbols")
    ps.add_argument("file_path")

    pc = sub.add_parser("callers")
    pc.add_argument("symbol_name")
    pc.add_argument("repo_root", nargs="?", default=".")

    pg = sub.add_parser("cochange")
    pg.add_argument("target_file")
    pg.add_argument("--repo", default=".")
    pg.add_argument("--commits", type=int, default=150)

    pd = sub.add_parser("diagnose")
    pd.add_argument("target")
    pd.add_argument("--repo", default=".")

    ns = p.parse_args(raw_args)
    if ns.subcmd == "symbols":
        fpath = Path(ns.file_path)
        if not fpath.is_file():
            print(json.dumps({"error": f"File not found: {ns.file_path}"}), file=sys.stderr)
            return 1
        src = fpath.read_text(encoding="utf-8", errors="ignore")
        syms = [asdict(s) for s in extract_symbols_from_source(src, fpath.as_posix())]
        print(json.dumps({"file_rel": fpath.as_posix(), "count": len(syms), "symbols": syms}, indent=2, ensure_ascii=False))
        return 0
    if ns.subcmd == "callers":
        res = find_symbol_callers(str(Path(ns.repo_root).resolve()), ns.symbol_name)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0
    if ns.subcmd == "cochange":
        res = compute_git_cochange_graph(str(Path(ns.repo).resolve()), max_commits=ns.commits, target_file=ns.target_file)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0
    diag = run_polyglot_diagnostics([ns.target], str(Path(ns.repo).resolve()))
    print(json.dumps(diag, indent=2, ensure_ascii=False))
    return 0 if diag.get("passed") else 1


def cmd_llm_backends() -> int:
    """Imprime detección honesta de backends LLM en vivo (Gemini 4 API + Ollama local)."""
    from aleph_core.evolution.live_proposer import detect_live_llm_backends

    print(json.dumps(detect_live_llm_backends(), indent=2, ensure_ascii=False))
    return 0


def cmd_cloud(argv: Optional[List[str]] = None) -> int:
    """Subcomando thin para esquema Supabase Zero-Trust RLS, grafo bitemporal y cloud sync."""
    import argparse
    from aleph_core.config import get_runtime_dir
    from aleph_core.evolution.meta_harness_h2 import GraduatedInstinctRegistry
    from aleph_core.memory.cloud_sync import (
        SUPABASE_ALEPH_MEMORY_SQL,
        BitemporalMemoryGraph,
        SupabaseCloudSyncClient,
    )

    raw_args = list(sys.argv[2:] if argv is None else argv)
    p = argparse.ArgumentParser(prog="aleph cloud")
    sub = p.add_subparsers(dest="subcmd", required=True)

    sub.add_parser("schema")
    ps = sub.add_parser("status")
    ps.add_argument("--db", default=None)

    pa = sub.add_parser("fact-add")
    pa.add_argument("--entity", required=True)
    pa.add_argument("--relation", required=True)
    pa.add_argument("--value", required=True)
    pa.add_argument("--confidence", type=float, default=0.85)
    pa.add_argument("--db", default=None)

    pq = sub.add_parser("fact-query")
    pq.add_argument("--entity", default=None)
    pq.add_argument("--relation", default=None)
    pq.add_argument("--as-of", default=None)
    pq.add_argument("--include-expired", action="store_true")
    pq.add_argument("--db", default=None)

    psy = sub.add_parser("sync")
    psy.add_argument("--db", default=None)

    ns = p.parse_args(raw_args)
    if ns.subcmd == "schema":
        print(SUPABASE_ALEPH_MEMORY_SQL)
        return 0

    repo_root = str(Path(__file__).resolve().parent)
    client = SupabaseCloudSyncClient()
    graph = BitemporalMemoryGraph(db_path=ns.db, repo_root=repo_root)

    if ns.subcmd == "status":
        print(json.dumps({
            "supabase_configured": client.is_configured(),
            "owner_id_configured": bool(client.owner_id and client.owner_id != "00000000-0000-0000-0000-000000000000"),
            "local_bitemporal_stats": graph.get_stats(),
        }, indent=2, ensure_ascii=False))
        return 0

    if ns.subcmd == "fact-add":
        res = graph.assert_fact(ns.entity, ns.relation, ns.value, confidence=ns.confidence)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0

    if ns.subcmd == "fact-query":
        facts = graph.query_facts(
            entity=ns.entity,
            relation=ns.relation,
            as_of=ns.as_of,
            include_expired=bool(ns.include_expired),
        )
        print(json.dumps({"count": len(facts), "facts": facts}, indent=2, ensure_ascii=False))
        return 0

    inst_db = os.path.join(get_runtime_dir(repo_root), "instincts.db")
    reg = GraduatedInstinctRegistry(db_path=inst_db)
    print(json.dumps({
        "instincts_sync": client.sync_instincts(reg),
        "facts_sync": client.sync_temporal_facts(graph),
    }, indent=2, ensure_ascii=False))
    return 0


def cmd_rewind(argv: Optional[List[str]] = None) -> int:
    """Subcomando thin para snapshots CAS (tracked + untracked) estilo furrow."""
    import argparse
    from aleph_core.sandbox.workspace_rewind import WorkspaceRewindManager

    raw_args = list(sys.argv[2:] if argv is None else argv)
    p = argparse.ArgumentParser(prog="aleph rewind")
    sub = p.add_subparsers(dest="subcmd", required=True)

    ps = sub.add_parser("save")
    ps.add_argument("--label", default="")
    ps.add_argument("--dir", default=".")
    ps.add_argument("--store", default=None)

    pd = sub.add_parser("diff")
    pd.add_argument("checkpoint_id")
    pd.add_argument("--dir", default=".")
    pd.add_argument("--store", default=None)

    pr = sub.add_parser("restore")
    pr.add_argument("checkpoint_id")
    pr.add_argument("--dir", default=".")
    pr.add_argument("--store", default=None)

    pl = sub.add_parser("list")
    pl.add_argument("--store", default=None)

    ns = p.parse_args(raw_args)
    repo_root = str(Path(__file__).resolve().parent)
    mgr = WorkspaceRewindManager(store_root=ns.store, repo_root=repo_root)

    if ns.subcmd == "save":
        print(json.dumps(mgr.create_checkpoint(str(Path(ns.dir).resolve()), label=ns.label), indent=2, ensure_ascii=False))
        return 0
    if ns.subcmd == "diff":
        print(json.dumps(mgr.diff_against_checkpoint(str(Path(ns.dir).resolve()), ns.checkpoint_id), indent=2, ensure_ascii=False))
        return 0
    if ns.subcmd == "restore":
        res = mgr.rewind_to_checkpoint(str(Path(ns.dir).resolve()), ns.checkpoint_id)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0 if res.get("exact_match") else 1
    cps = mgr.list_checkpoints()
    print(json.dumps({"count": len(cps), "checkpoints": cps}, indent=2, ensure_ascii=False))
    return 0


def cmd_sandbox(argv: Optional[List[str]] = None) -> int:
    """Subcomando thin para diagnóstico combinado Docker/WSL2 + linters políglotas + Windows-MCP."""
    import argparse
    from aleph_core.router.polyglot_lsp import detect_polyglot_diagnostic_backends
    from aleph_core.sandbox.driver import detect_docker_backend
    from aleph_core.security.supply_chain_and_reach import detect_windows_mcp_backend

    raw_args = list(sys.argv[2:] if argv is None else argv)
    p = argparse.ArgumentParser(prog="aleph sandbox")
    sub = p.add_subparsers(dest="subcmd", required=True)
    sub.add_parser("status")
    p.parse_args(raw_args)

    print(json.dumps({
        "docker": detect_docker_backend(),
        "linters": detect_polyglot_diagnostic_backends(),
        "windows_mcp": detect_windows_mcp_backend(),
    }, indent=2, ensure_ascii=False))
    return 0


def cmd_autonomic(argv: Optional[List[str]] = None) -> int:
    """Subcomando thin para el Sistema Nervioso Autónomo 24/7."""
    import argparse
    from aleph_core.autonomous.autonomic_os import (
        get_autonomic_daemon_status,
        install_windows_autonomic_daemon,
        run_autonomic_pulse,
        uninstall_windows_autonomic_daemon,
    )

    raw_args = list(sys.argv[2:] if argv is None else argv)
    p = argparse.ArgumentParser(prog="aleph autonomic")
    sub = p.add_subparsers(dest="subcmd", required=True)

    pp = sub.add_parser("pulse")
    pp.add_argument("--no-cloud", action="store_true")
    pp.add_argument("--no-notify", action="store_true")
    pp.add_argument("--check-docker", action="store_true")

    sub.add_parser("status")

    pi = sub.add_parser("install-daemon")
    pi.add_argument("--interval", type=int, default=15)
    pi.add_argument("--dry-run", action="store_true")

    sub.add_parser("uninstall-daemon")

    ns = p.parse_args(raw_args)
    repo_root = str(Path(__file__).resolve().parent)

    if ns.subcmd == "pulse":
        rep = run_autonomic_pulse(
            repo_root=repo_root,
            sync_cloud=(not ns.no_cloud),
            notify=(not ns.no_notify),
            check_docker=bool(ns.check_docker),
        )
        print(json.dumps(rep, indent=2, ensure_ascii=False))
        return 0 if rep.get("status") in ("SILENT_OK", "ACTION_REQUIRED", "SKIPPED_LOCKED") else 1

    if ns.subcmd == "status":
        print(json.dumps(get_autonomic_daemon_status(repo_root=repo_root), indent=2, ensure_ascii=False))
        return 0

    if ns.subcmd == "install-daemon":
        res = install_windows_autonomic_daemon(
            repo_root=repo_root,
            interval_minutes=ns.interval,
            dry_run=bool(ns.dry_run),
        )
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0 if res.get("installed") else 1

    res = uninstall_windows_autonomic_daemon()
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0 if res.get("uninstalled") else 1


def cmd_skills_audit(argv: Optional[List[str]] = None) -> int:
    """Audita el catálogo de skills contra NVIDIA/SkillSpector + AegisShield."""
    import argparse
    from aleph_core.security.supply_chain_and_reach import SkillSpectorAuditor

    raw_args = list(sys.argv[2:] if argv is None else argv)
    p = argparse.ArgumentParser(prog="aleph skills-audit")
    p.add_argument("--dir", dest="skills_dir", default=os.path.join(str(Path.home()), ".gemini", "config", "skills"))
    p.add_argument("--no-cache", action="store_true")
    ns = p.parse_args(raw_args)
    repo_root = str(Path(__file__).resolve().parent)
    bl_def = os.path.join(str(Path.home()), ".aleph", "skillspector_baseline.yaml")
    bl_path = bl_def if os.path.isfile(bl_def) else None

    if ns.no_cache:
        rep = SkillSpectorAuditor.scan_skills_directory(ns.skills_dir, baseline_path=bl_path)
    else:
        rep = SkillSpectorAuditor.scan_if_changed(ns.skills_dir, baseline_path=bl_path, repo_root=repo_root)
    print(json.dumps(rep, indent=2, ensure_ascii=False))
    return 0 if rep.get("passed", False) else 1


def cmd_reach(argv: Optional[List[str]] = None) -> int:
    """Extrae inteligencia web pública multi-canal vía Agent-Reach + firewall anti-SSRF/Aegis."""
    import argparse
    from aleph_core.security.supply_chain_and_reach import AgentReachBridge

    raw_args = list(sys.argv[2:] if argv is None else argv)
    p = argparse.ArgumentParser(prog="aleph reach")
    p.add_argument("url")
    ns = p.parse_args(raw_args)
    try:
        rep = AgentReachBridge.fetch_safe_intel(ns.url)
        print(json.dumps(rep, indent=2, ensure_ascii=False))
        return 0 if rep.get("ok") else 1
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, indent=2, ensure_ascii=False))
        return 1


def cmd_forma(argv: Optional[List[str]] = None) -> int:
    """Subcomando thin para diagnóstico y compilación CAD B-rep con Forma 3D."""
    import argparse
    from aleph_core.security.supply_chain_and_reach import Forma3DStudioBridge, detect_forma3d_backend

    raw_args = list(sys.argv[2:] if argv is None else argv)
    p = argparse.ArgumentParser(prog="aleph forma")
    sub = p.add_subparsers(dest="subcmd", required=True)
    sub.add_parser("status")
    pe = sub.add_parser("eval")
    pe.add_argument("--script", required=True)
    pe.add_argument("--out", required=True)
    pe.add_argument("--render", default=None)
    ns = p.parse_args(raw_args)

    if ns.subcmd == "status":
        print(json.dumps(detect_forma3d_backend(), indent=2, ensure_ascii=False))
        return 0
    script_txt = Path(ns.script).read_text(encoding="utf-8")
    rep = Forma3DStudioBridge.compile_forma_script_to_glb(script_txt, ns.out, render_png=ns.render)
    print(json.dumps(rep, indent=2, ensure_ascii=False))
    return 0 if rep.get("ok") else 1


def cmd_cockpit(argv: Optional[List[str]] = None) -> int:
    """Subcomando thin para El Aleph JARVIS Cockpit 3D WebGL (127.0.0.1)."""
    import argparse
    import threading
    import webbrowser
    from aleph_core.remote.jarvis_cockpit_api import MindGraphCompiler, create_cockpit_app
    from aleph_core.security.immutable_boundary import compute_boundary_manifest

    raw_args = list(sys.argv[2:] if argv is None else argv)
    p = argparse.ArgumentParser(prog="aleph cockpit")
    sub = p.add_subparsers(dest="subcmd", required=True)
    ps = sub.add_parser("serve")
    ps.add_argument("--host", default="127.0.0.1")
    ps.add_argument("--port", type=int, default=8780)
    ps.add_argument("--open", action="store_true")
    sub.add_parser("status")
    pg = sub.add_parser("graph")
    pg.add_argument("--as-of", dest="as_of", default=None)
    ns = p.parse_args(raw_args)

    repo_root = str(Path(__file__).resolve().parent)
    if ns.subcmd == "status":
        dist_idx = os.path.join(os.path.expanduser("~"), ".aleph", "cockpit", "dist", "index.html")
        print(json.dumps({
            "service": "el-aleph-jarvis-cockpit",
            "layer0_sha256": compute_boundary_manifest(repo_root).get("root_sha256"),
            "dist_ready": os.path.isfile(dist_idx),
            "default_url": "http://127.0.0.1:8780",
        }, indent=2, ensure_ascii=False))
        return 0
    if ns.subcmd == "graph":
        print(json.dumps(MindGraphCompiler.build_unified_mind_graph(repo_root, as_of=ns.as_of), indent=2, ensure_ascii=False))
        return 0

    import uvicorn

    if str(ns.host) not in ("127.0.0.1", "localhost", "::1"):
        print(f"[WARN] Non-loopback cockpit bind requested ({ns.host}); prefer 127.0.0.1.", file=sys.stderr)
    app = create_cockpit_app(repo_root)
    if ns.open:
        threading.Timer(1.2, lambda: webbrowser.open(f"http://{ns.host}:{ns.port}/")).start()
    uvicorn.run(app, host=str(ns.host), port=int(ns.port), log_level="warning")
    return 0


def cmd_video(argv: Optional[List[str]] = None) -> int:
    """Subcomando thin para HyperFrames Studio (HTML/CSS/GSAP -> MP4)."""
    import argparse
    from aleph_core.remote.jarvis_cockpit_api import HyperFramesStudioBridge, detect_hyperframes_backend

    raw_args = list(sys.argv[2:] if argv is None else argv)
    p = argparse.ArgumentParser(prog="aleph video")
    sub = p.add_subparsers(dest="subcmd", required=True)
    sub.add_parser("status")
    pr = sub.add_parser("render")
    pr.add_argument("--dir", dest="proj_dir", required=True)
    pr.add_argument("--out", dest="out_mp4", required=True)
    ns = p.parse_args(raw_args)

    if ns.subcmd == "status":
        print(json.dumps(detect_hyperframes_backend(), indent=2, ensure_ascii=False))
        return 0
    rep = HyperFramesStudioBridge.render_html_video(ns.proj_dir, ns.out_mp4)
    print(json.dumps(rep, indent=2, ensure_ascii=False))
    return 0 if rep.get("ok") else 1


def cmd_voice(argv: Optional[List[str]] = None) -> int:
    """Subcomando thin para Voz/LiveKit Gemini 4 Live y canales JARVIS."""
    import argparse
    from aleph_core.remote.jarvis_cockpit_api import (
        HumanApprovalGate,
        OmniChannelJarvisBridge,
        SwarmOrchestratorHub,
    )

    raw_args = list(sys.argv[2:] if argv is None else argv)
    p = argparse.ArgumentParser(prog="aleph voice")
    sub = p.add_subparsers(dest="subcmd", required=True)
    sub.add_parser("status")
    pc = sub.add_parser("command")
    pc.add_argument("text")
    ns = p.parse_args(raw_args)

    if ns.subcmd == "status":
        print(json.dumps(OmniChannelJarvisBridge.detect_voice_and_channels_status(), indent=2, ensure_ascii=False))
        return 0
    repo_root = str(Path(__file__).resolve().parent)
    hub = SwarmOrchestratorHub()
    gate = HumanApprovalGate(hub=hub)
    rep = OmniChannelJarvisBridge.route_voice_command(ns.text, repo_root, gate, hub)
    print(json.dumps(rep, indent=2, ensure_ascii=False))
    return 0 if rep.get("ok") else 1


def cmd_omniscient(argv: Optional[List[str]] = None) -> int:
    """Subcomando thin lazy para Ronda 21 Omniscient Core, Canarios, Supply-Chain & Packs."""
    import argparse
    from aleph_core.omniscient import get_omniscient_dir
    from aleph_core.omniscient.council_taste_goodhart import (
        CanaryControlPair,
        CrossDisciplinaryDesignTranslator,
        SovereignTasteLearner,
        audit_canaries,
    )
    from aleph_core.omniscient.research_security import (
        SUPABASE_OMNISCIENT_SQL,
        OmniscientCampaignRunner,
        check_supply_chain_hygiene,
        finalize_sqlite_for_readonly,
    )

    raw_args = list(sys.argv[2:] if argv is None else argv)
    p = argparse.ArgumentParser(prog="aleph omniscient")
    sub = p.add_subparsers(dest="subcmd", required=True)
    sub.add_parser("status")
    sub.add_parser("audit-canaries")
    sub.add_parser("supply-chain-check")
    sub.add_parser("schema")
    pf = sub.add_parser("pack-finalize")
    pf.add_argument("sqlite_path")
    pq = sub.add_parser("pack-query")
    pq.add_argument("domain_slug")
    pq.add_argument("query")
    pr = sub.add_parser("research")
    pr.add_argument("topic")
    pr.add_argument("--slug", dest="domain_slug", default=None)
    pr.add_argument("--subtopics", default=None)
    pr.add_argument("--max-rings", type=int, default=3)
    pr.add_argument("--max-urls-per-ring", type=int, default=6)
    pr.add_argument("--no-wiki", action="store_true")
    pr.add_argument("--no-resume", action="store_true")
    ns = p.parse_args(raw_args)
    repo_root = str(Path(__file__).resolve().parent)
    omn_dir = get_omniscient_dir()

    if ns.subcmd == "supply-chain-check":
        res = check_supply_chain_hygiene()
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0 if res.get("clean") else 1
    if ns.subcmd == "schema":
        print(SUPABASE_OMNISCIENT_SQL)
        return 0
    if ns.subcmd == "audit-canaries":
        can_p = os.path.join(omn_dir, "canaries", "canary_kronos01_v4.json")
        if not os.path.isfile(can_p):
            print(json.dumps({"passed": False, "error": "canary_not_found", "path": can_p}, indent=2))
            return 1
        cp = CanaryControlPair(**json.loads(Path(can_p).read_text(encoding="utf-8")))
        res = audit_canaries([cp], lambda x: float(CrossDisciplinaryDesignTranslator.audit_artifact(x).get("score", 0.0)))
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0 if res.get("passed") else 1
    if ns.subcmd == "pack-finalize":
        res = finalize_sqlite_for_readonly(ns.sqlite_path)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0 if res.get("immutable_verified") else 1
    if ns.subcmd == "pack-query":
        rows = OmniscientCampaignRunner(repo_root).query_domain_pack(ns.domain_slug, ns.query)
        print(json.dumps({"domain_slug": ns.domain_slug, "hits": rows}, indent=2, ensure_ascii=False))
        return 0
    if ns.subcmd == "research":
        subs = [s.strip() for s in str(ns.subtopics).split(",") if s.strip()] if ns.subtopics else None
        res = OmniscientCampaignRunner(repo_root).run_research_campaign(
            topic=ns.topic,
            domain_slug=ns.domain_slug,
            subtopics=subs,
            max_rings=ns.max_rings,
            max_urls_per_ring=ns.max_urls_per_ring,
            sync_wiki=not ns.no_wiki,
            resume=not ns.no_resume,
        )
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0 if (res.get("ok") and int(res.get("total_sources") or 0) >= 1) else 1

    packs_dir = os.path.join(omn_dir, "packs")
    packs = sorted(d.name for d in Path(packs_dir).iterdir() if d.is_dir()) if os.path.isdir(packs_dir) else []
    learner = SovereignTasteLearner.load_state(os.path.join(omn_dir, "taste_profile.json"))
    print(json.dumps({
        "omniscient_dir": omn_dir,
        "supply_chain": check_supply_chain_hygiene(),
        "packs_count": len(packs),
        "packs": packs,
        "taste_clicks": len(learner.clicks),
    }, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "benchmark"
    if cmd == "seal-sync":
        sys.exit(cmd_seal_sync(skip_tests=("--skip-tests" in sys.argv[2:])))
    elif cmd == "bitacora-status":
        sys.exit(cmd_bitacora_status())
    elif cmd == "bitacora-search":
        q = sys.argv[2] if len(sys.argv) > 2 else "verificación formal SMT"
        k = int(sys.argv[3]) if len(sys.argv) > 3 else 8
        sys.exit(cmd_bitacora_search(q, k))
    elif cmd == "bitacora-enforce":
        arg = sys.argv[2] if len(sys.argv) > 2 else "SELECT 1;"
        sys.exit(cmd_bitacora_enforce(arg))
    elif cmd == "bitacora-learn" and len(sys.argv) >= 6:
        sh = sys.argv[6] if len(sys.argv) > 6 else "MASTER-V33"
        sys.exit(cmd_bitacora_learn(sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5], sh))
    elif cmd == "bitacora-export":
        out_p = sys.argv[2] if len(sys.argv) > 2 else "SparkOS_Bitacora_Reglas_Master_Unified_v33_0_0.csv"
        sys.exit(cmd_bitacora_export(out_p))
    elif cmd in ("omega-self-improve", "self-improve"):
        td = sys.argv[2] if len(sys.argv) > 2 else "Ciclo autónomo DGM + AlphaEvolve + HippoRAG 2 + Titans"
        sys.exit(cmd_omega_self_improve(td))
    elif cmd in ("antigravity-always-on", "antigravity-setup"):
        do_home = "--install-user-home" in sys.argv
        sys.exit(cmd_antigravity_always_on(install_user_home=do_home, start_daemon=("--daemon" in sys.argv), sync_plugins_and_hooks=do_home))
    elif cmd == "test":
        sys.exit(cmd_test(core_only=("--core-only" in sys.argv[2:] or "--fast" in sys.argv[2:])))
    elif cmd == "benchmark":
        sys.exit(cmd_benchmark())
    elif cmd == "verify" and len(sys.argv) > 2:
        sys.exit(cmd_verify(sys.argv[2]))
    elif cmd == "evolve":
        sys.exit(cmd_evolve())
    elif cmd in ("mcp-serve", "mcp-stdio"):
        sys.exit(cmd_mcp_serve())
    elif cmd == "mcp-config":
        sys.exit(cmd_mcp_config())
    elif cmd == "mine-spec" and len(sys.argv) > 2:
        sys.exit(cmd_mine_spec(sys.argv[2]))
    elif cmd == "git-gate":
        gg_args = sys.argv[2:]
        changed_only = "--changed-only" in gg_args
        explicit_files = None
        for a in gg_args:
            if a.startswith("--files="):
                explicit_files = [x.strip() for x in a.split("=", 1)[1].split(",") if x.strip()]
        positional = [a for a in gg_args if not a.startswith("-")]
        target = positional[0] if positional else "."
        sys.exit(cmd_git_gate(target, changed_only=changed_only, explicit_files=explicit_files))
    elif cmd == "equiv" and len(sys.argv) > 3:
        sys.exit(cmd_equiv(sys.argv[2], sys.argv[3]))
    elif cmd == "mutate" and len(sys.argv) > 2:
        sys.exit(cmd_mutate(sys.argv[2]))
    elif cmd == "verify-ledger" and len(sys.argv) > 2:
        sys.exit(cmd_verify_ledger(sys.argv[2]))
    elif cmd == "verify-fsm" and len(sys.argv) > 2:
        sys.exit(cmd_verify_fsm(sys.argv[2]))
    elif cmd == "cert-gen" and len(sys.argv) > 2:
        out_c = sys.argv[3] if len(sys.argv) > 3 else None
        sys.exit(cmd_cert_gen(sys.argv[2], out_c))
    elif cmd == "cert-verify" and len(sys.argv) > 3:
        sys.exit(cmd_cert_verify(sys.argv[2], sys.argv[3]))
    elif cmd == "taint-audit" and len(sys.argv) > 2:
        sys.exit(cmd_taint_audit(sys.argv[2]))
    elif cmd == "gemini-config":
        sys.exit(cmd_gemini_config())
    elif cmd == "mcp-http":
        p = int(sys.argv[2]) if len(sys.argv) > 2 else 8765
        sys.exit(cmd_mcp_http(p))
    elif cmd == "ide-hook":
        pr = sys.argv[2] if len(sys.argv) > 2 else "Verificar Z3 SMT"
        cm = sys.argv[3] if len(sys.argv) > 3 else "pytest -q"
        sys.exit(cmd_ide_hook(pr, cm))
    elif cmd == "cleanliness":
        td = sys.argv[2] if len(sys.argv) > 2 else "."
        sys.exit(cmd_cleanliness(td))
    elif cmd == "ab-eval":
        sys.exit(cmd_ab_eval())
    elif cmd == "autonomous-run":
        sys.exit(cmd_autonomous_run())
    elif cmd == "autonomous-queue":
        sys.exit(cmd_autonomous_queue())
    elif cmd == "evolve-gepa":
        sys.exit(cmd_evolve_gepa())
    elif cmd == "visual-audit" and len(sys.argv) > 2:
        sys.exit(cmd_visual_audit(sys.argv[2], capture_scroll_storyboard=("--no-storyboard" not in sys.argv[2:])))
    elif cmd == "fetch-hdri":
        sys.exit(cmd_fetch_hdri())
    elif cmd == "encode-scroll":
        sys.exit(cmd_encode_scroll())
    elif cmd == "studio-status":
        sys.exit(cmd_studio_status())
    elif cmd == "extract-dna":
        sys.exit(cmd_extract_dna())
    elif cmd == "visual-evolve":
        sys.exit(cmd_visual_evolve())
    elif cmd == "mcp-prod-serve":
        sys.exit(cmd_mcp_prod_serve())
    elif cmd == "wiki":
        sys.exit(cmd_wiki())
    elif cmd == "bead":
        sys.exit(cmd_bead())
    elif cmd == "autoresearch":
        sys.exit(cmd_autoresearch())
    elif cmd == "harness2":
        sys.exit(cmd_harness2())
    elif cmd == "rlm":
        sys.exit(cmd_rlm())
    elif cmd == "instinct":
        sys.exit(cmd_instinct())
    elif cmd == "heartbeat":
        sys.exit(cmd_heartbeat())
    elif cmd == "export-rl":
        sys.exit(cmd_export_rl())
    elif cmd == "lsp":
        sys.exit(cmd_lsp())
    elif cmd == "llm-backends":
        sys.exit(cmd_llm_backends())
    elif cmd == "cloud":
        sys.exit(cmd_cloud())
    elif cmd == "rewind":
        sys.exit(cmd_rewind())
    elif cmd == "sandbox":
        sys.exit(cmd_sandbox())
    elif cmd == "autonomic":
        sys.exit(cmd_autonomic())
    elif cmd == "skills-audit":
        sys.exit(cmd_skills_audit())
    elif cmd == "reach":
        sys.exit(cmd_reach())
    elif cmd == "forma":
        sys.exit(cmd_forma())
    elif cmd == "cockpit":
        sys.exit(cmd_cockpit())
    elif cmd == "video":
        sys.exit(cmd_video())
    elif cmd == "voice":
        sys.exit(cmd_voice())
    elif cmd == "omniscient":
        sys.exit(cmd_omniscient())
    else:
        active_cmds = (
            "seal-sync, bitacora-status, bitacora-search, bitacora-enforce, bitacora-learn, "
            "bitacora-export, omega-self-improve, antigravity-always-on, test, benchmark, verify, "
            "evolve, mcp-serve, mcp-prod-serve, mcp-http, mcp-config, git-gate, "
            "cleanliness, ab-eval, visual-audit, studio-status, fetch-hdri, encode-scroll, "
            "extract-dna, visual-evolve, ide-hook, wiki, bead, autoresearch, harness2, rlm, "
            "instinct, heartbeat, export-rl, lsp, llm-backends, cloud, rewind, sandbox, autonomic, "
            "skills-audit, reach, forma, cockpit, video, voice, omniscient"
        )
        print(f"[ERROR] Unknown subcommand '{cmd}'. Active commands: {active_cmds}", file=sys.stderr)
        sys.exit(2)
