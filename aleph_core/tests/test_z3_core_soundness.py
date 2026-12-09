"""Solidez real AST/Z3 (Corte P0-B): 14+ casos obligatorios Verdaderos Positivos + Verdaderos Negativos (0% FP)."""
import ast
import unittest
from pathlib import Path

from aleph_core.verification.contracts import requires, ensures, invariant
from aleph_core.verification.pbt_fallback import PropertyBasedFallback
from aleph_core.verification.z3_prover import (
    GitSovereignGate,
    InterProceduralTaintAnalyzer,
    ProofStatus,
    SafetyDefectType,
    SemanticPatchEngine,
    SupabaseDeepRLSAndSecurityDefinerProver,
    Z3VerificationEngine,
)

ROOT = Path(__file__).resolve().parents[2]


def _verify(src: str, **kw):
    fn = ast.parse(src).body[0]
    return Z3VerificationEngine(timeout_ms=200).verify_function_ast(fn, source_code=src, **kw)


class TestZ3TruePositives(unittest.TestCase):
    """Verdaderos Positivos: defectos reales demostrables con contraejemplo no vacío."""

    def test_01_bad_int_div(self):
        r = _verify("def bad_div(a: int, b: int) -> int:\n    return a // b\n")
        self.assertEqual(r.status, ProofStatus.DEFECT_FOUND)
        self.assertEqual(r.defect_type, SafetyDefectType.ZERO_DIVISION)
        self.assertEqual(r.counterexample.get("b"), 0)
        self.assertTrue(r.witness_verified_at_runtime)

    def test_02_bad_float_div(self):
        r = _verify("def bad_fdiv(x: float, y: float) -> float:\n    return x / y\n")
        self.assertEqual(r.status, ProofStatus.DEFECT_FOUND)
        self.assertEqual(r.defect_type, SafetyDefectType.ZERO_DIVISION)
        self.assertEqual(r.counterexample.get("y"), 0)

    def test_03_bad_null_param(self):
        r = _verify("def bad_null(x: Optional[str] = None) -> str:\n    return x.strip()\n")
        self.assertEqual(r.status, ProofStatus.DEFECT_FOUND)
        self.assertEqual(r.defect_type, SafetyDefectType.NULL_DEREFERENCE)
        self.assertIsNotNone(r.counterexample)
        self.assertNotEqual(r.counterexample, {})
        self.assertIsNone(r.counterexample.get("x", "MISSING"))
        self.assertTrue(r.witness_verified_at_runtime)

    def test_04_bad_null_union_py310(self):
        r = _verify("def bad_null_py310(x: str | None = None) -> int:\n    return len(x.upper())\n")
        self.assertEqual(r.status, ProofStatus.DEFECT_FOUND)
        self.assertEqual(r.defect_type, SafetyDefectType.NULL_DEREFERENCE)
        self.assertNotEqual(r.counterexample, {})
        self.assertIsNone(r.counterexample.get("x", "MISSING"))

    def test_05_bad_null_local_assign(self):
        r = _verify('def bad_local(flag: bool) -> str:\n    v = None if flag else "ok"\n    return v.strip()\n')
        self.assertEqual(r.status, ProofStatus.DEFECT_FOUND)
        self.assertEqual(r.defect_type, SafetyDefectType.NULL_DEREFERENCE)
        self.assertNotEqual(r.counterexample, {})
        self.assertTrue(r.witness_verified_at_runtime)

    def test_06_bad_oob_literal_and_param(self):
        r1 = _verify("def bad_oob() -> int:\n    arr = [10, 20, 30]\n    return arr[5]\n")
        self.assertEqual(r1.status, ProofStatus.DEFECT_FOUND)
        self.assertEqual(r1.defect_type, SafetyDefectType.OUT_OF_BOUNDS)
        self.assertTrue(r1.witness_verified_at_runtime)

        r2 = _verify("def unsafe_lookup(items: list, idx: int):\n    return items[idx]\n")
        self.assertEqual(r2.status, ProofStatus.DEFECT_FOUND)
        self.assertEqual(r2.defect_type, SafetyDefectType.OUT_OF_BOUNDS)

    def test_07_taint_interprocedural(self):
        vuln_src = (
            "def build_q(q: str) -> str:\n"
            '    return f"SELECT * FROM users WHERE name = {q}"\n\n'
            "def endpoint(user_input: str, cursor):\n"
            "    sql = build_q(user_input)\n"
            "    return cursor.execute(sql)\n"
        )
        rep_vuln = InterProceduralTaintAnalyzer.analyze_codebase({"app.py": vuln_src})
        self.assertFalse(rep_vuln.secure)
        self.assertGreaterEqual(len(rep_vuln.vulnerabilities_detected), 1)

        safe_src = (
            "def safe_endpoint(user_input: str, cursor):\n"
            "    clean = sanitize(user_input)\n"
            "    return cursor.execute(clean)\n"
        )
        rep_safe = InterProceduralTaintAnalyzer.analyze_codebase({"safe.py": safe_src})
        self.assertTrue(rep_safe.secure)

    def test_08_supabase_rls_deep(self):
        bad_sql = (
            "CREATE TABLE public.orders (id uuid primary key, user_id uuid);\n"
            "CREATE POLICY p_upd ON public.orders FOR UPDATE USING (auth.uid() = user_id);\n"
        )
        rep_bad = SupabaseDeepRLSAndSecurityDefinerProver.audit_deep_rls(bad_sql)
        self.assertFalse(rep_bad.deep_rls_zero_trust_proven)
        self.assertFalse(rep_bad.force_rls_enforced)
        self.assertFalse(rep_bad.with_check_completeness_proven)

        good_sql = (
            "CREATE TABLE public.orders (id uuid primary key, user_id uuid);\n"
            "ALTER TABLE public.orders ENABLE ROW LEVEL SECURITY;\n"
            "ALTER TABLE public.orders FORCE ROW LEVEL SECURITY;\n"
            "CREATE POLICY p_upd ON public.orders FOR UPDATE "
            "USING (auth.uid() = user_id) WITH CHECK (auth.uid() = user_id);\n"
        )
        rep_good = SupabaseDeepRLSAndSecurityDefinerProver.audit_deep_rls(good_sql)
        self.assertTrue(rep_good.deep_rls_zero_trust_proven, rep_good.violations)

    def test_bitvectors_invariant_pbt_and_semantic_patch(self):
        r_ov = _verify("def add_nums(x: int, y: int) -> int:\n    return x + y\n", use_bitvectors=True)
        self.assertEqual(r_ov.status, ProofStatus.DEFECT_FOUND)
        self.assertEqual(r_ov.defect_type, SafetyDefectType.INTEGER_OVERFLOW)

        def _clamp(v: int, lo: int, hi: int) -> int:
            return max(lo, min(hi, v))

        pbt = PropertyBasedFallback.run_property_check(
            func=_clamp,
            precondition_fn=lambda v, lo, hi: lo <= hi,
            property_fn=lambda result, v, lo, hi: lo <= result <= hi,
            max_examples=80,
        )
        self.assertTrue(pbt.passed)

        patch = SemanticPatchEngine().apply_function_replacement(
            "def f(a: int, b: int) -> int:\n    return a + b\n",
            "f",
            '@requires("b != 0")\ndef f(a: int, b: int) -> int:\n    return a // b\n',
        )
        self.assertTrue(patch.success)
        self.assertTrue(patch.formal_proof_passed)


class TestZ3TrueNegativesZeroFP(unittest.TestCase):
    """Verdaderos Negativos: 0% falsos positivos sobre Python moderno y aleph_core/ completo."""

    def test_09_typed_subscripts_ignored(self):
        src = "def cli_fn(argv: Optional[List[str]] = None, meta: Dict[str, Tuple[int, str]] = {}) -> List[Optional[str]]:\n    return []\n"
        r = _verify(src)
        self.assertEqual(r.status, ProofStatus.PROVEN_SAFE, r)

    def test_10_type_checking_and_annassign(self):
        src = (
            "def helper(a: int) -> int:\n"
            "    if TYPE_CHECKING:\n"
            "        bad = arr[10]\n"
            "    items: Dict[str, List[int]] = {}\n"
            "    return a + 1\n"
        )
        r = _verify(src)
        self.assertNotEqual(r.status, ProofStatus.DEFECT_FOUND, r)

    def test_11_pathlib_slash_not_division(self):
        src = 'def build_path(base: Path, name: str) -> Path:\n    return base / name / "out.json"\n'
        r = _verify(src)
        self.assertNotEqual(r.status, ProofStatus.DEFECT_FOUND, r)

    def test_12_external_calls_no_empty_counterexample(self):
        src = (
            "def runner() -> int:\n"
            "    cfg = RemoteMCPConfig.from_env()\n"
            "    print(json.dumps(cfg.to_dict()))\n"
            "    return 0\n"
        )
        r = _verify(src)
        self.assertNotEqual(r.status, ProofStatus.DEFECT_FOUND, r)
        self.assertEqual(r.status, ProofStatus.PROVEN_SAFE)

    def test_13_guarded_null_and_div_proven_safe(self):
        src = (
            "def safe_fn(x: Optional[str], a: int, b: int) -> str:\n"
            "    if x is None or b == 0:\n"
            '        return "0"\n'
            "    _ = a // b\n"
            "    return x.strip()\n"
        )
        r = _verify(src)
        self.assertEqual(r.status, ProofStatus.PROVEN_SAFE, r)

    def test_14_git_sovereign_gate_full_aleph_core_zero_fp(self):
        files = {
            str(p.relative_to(ROOT)): p.read_text(encoding="utf-8", errors="ignore")
            for p in (ROOT / "aleph_core").rglob("*.py")
            if "tests" not in p.parts and "__pycache__" not in p.parts
        }
        rep = GitSovereignGate.audit_files_dict(files)
        self.assertEqual(rep.blocking_defects, [], rep.blocking_defects[:5])
        self.assertTrue(rep.safe_to_commit)


if __name__ == "__main__":
    unittest.main()
