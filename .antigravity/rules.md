# El Aleph v33.0.0 Sovereign Master Kernel — Google Antigravity Always-On Rules

## 1. Mandato Operativo Permanente (Always-On)
Este workspace está gobernado en tiempo real por **El Aleph v33.0.0 Sovereign Master Kernel** (Kernel Unificado + Bóveda Activa `.aleph` FTS5).
- **Servidor MCP Activo**: `el-aleph-sovereign` (`aleph_cli.py mcp-stdio` y ASGI Remoto OAuth 2.1 `aleph_cli.py mcp-prod-serve`).
- **Perfil `sovereign` (12 herramientas <= 2,200 BPE)** y descubrimiento progresivo BM25 (`aleph_discover_or_invoke`, `tools/search` y `profile="compact"` / `profile="core"`). Solo las 9 verificadas como solo-lectura se auto-aprueban (`SAFE_AUTO_APPROVE_TOOLS` en `aleph_cli.py`); el resto (p. ej. `aleph_apply_semantic_patch`, `aleph_bitacora_learn_experiential_rule`, `aleph_omega_dgm_alphaevolve_self_improve`) pide confirmación humana. `trust: false`.
- **Núcleo Formal Vivo Z3/SMT** (`Z3VerificationEngine`, `CEGISRepairEngine`, `GitSovereignGate`, `RelationalEquivalenceProver`, `InterProceduralTaintAnalyzer`, `SupabaseDeepRLSAndSecurityDefinerProver` y `ast_smt.py` con `prove_formula_unsat`).

## 2. Compuertas Obligatorias por Dominio en Google Antigravity
1. **Antes de escribir o parchear código Python/Rust/TS/SQL (`NODE-01` & `NODE-06`)**:
   - Invocar `aleph_verify_and_repair` o `aleph_git_sovereign_gate_audit` o `aleph_apply_semantic_patch` (modifica archivos: confirmar) para verificar ausencia de `ZeroDivision`, `BoundsError`, `NullDereference` y preservación de equivalencia relacional.
2. **Antes de entregar interfaces UI/UX, CSS o componentes Web (`NODE-02` & `.aleph`)**:
   - Invocar `aleph_visual_browser_audit` y `aleph_studio_media_backends` para validar contraste WCAG 2.2 AA, targets táctiles y medios sin literales duros.
3. **Antes de ejecutar migraciones SQL, políticas RLS o esquemas Supabase/PostgreSQL 18 (`NODE-03`)**:
   - Invocar `aleph_verify_deep_supabase_rls`.
4. **Antes de exponer endpoints, autenticación, criptografía o agentes (`NODE-04`)**:
   - Invocar `aleph_analyze_interprocedural_taint` y `aleph_bitacora_enforce_pre_turn_gate`.
5. **Para exploración, contratos y pruebas formales adicionales (`NODE-05`)**:
   - Invocar `aleph_discover_or_invoke` (`discover` / `describe` / `invoke` sobre `aleph_mine_symbolic_specifications`, `aleph_prove_relational_equivalence`, `aleph_verify_double_entry_ledger`, `aleph_verify_state_machine_invariants` y `aleph_run_mutation_testing`).
