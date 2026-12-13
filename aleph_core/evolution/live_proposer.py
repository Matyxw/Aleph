"""Proposer LLM real unificado (Gemini 4 + Ollama local + parsing blindado anti-alucinación Capa 0)."""
from __future__ import annotations

import ast
import json
import logging
import os
import re
import shutil
import urllib.error
import urllib.request
from typing import Any, Callable, Dict, List, Optional, Tuple

from aleph_core.evolution.autoresearch_ratchet import Proposal, RatchetContext
from aleph_core.evolution.meta_harness_h2 import (
    EDITABLE_HARNESS_SURFACES,
    HarnessCandidate,
    HarnessManifest8,
    MetaHarnessTraceStore,
    SurfaceEdit,
)
from aleph_core.security.aegis_shield import AegisShield
from aleph_core.security.immutable_boundary import (
    IMMUTABLE_LAYER0_RELPATHS,
    ImmutableBoundaryViolation,
    assert_mutable_surface,
)

_LOG = logging.getLogger(__name__)
_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


def detect_live_llm_backends(timeout_sec: float = 1.5) -> Dict[str, Any]:
    """Detecta honestamente credenciales Gemini y daemon/modelos Ollama sin leer secretos."""
    has_gemini = bool(
        os.environ.get("GEMINI_API_KEY", "").strip()
        or os.environ.get("GOOGLE_API_KEY", "").strip()
    )
    ollama_cli = shutil.which("ollama")
    ollama_running = False
    ollama_models: List[str] = []

    try:
        req = urllib.request.Request("http://127.0.0.1:11434/api/tags", method="GET")
        with urllib.request.urlopen(req, timeout=max(0.2, float(timeout_sec))) as resp:
            if getattr(resp, "status", 200) == 200:
                payload = json.loads(resp.read().decode("utf-8", errors="replace"))
                ollama_running = True
                raw_models = payload.get("models", []) if isinstance(payload, dict) else []
                ollama_models = [
                    str(m.get("name"))
                    for m in raw_models
                    if isinstance(m, dict) and m.get("name")
                ]
    except Exception as exc:
        _LOG.debug("Ollama local probe unavailable: %s", exc)
        ollama_running = False
        ollama_models = []

    compat_eps: List[Any] = []
    try:
        from aleph_core.router.llm_adapter import discover_openai_compat_endpoints

        compat_eps = discover_openai_compat_endpoints(probe_local_timeout=min(float(timeout_sec), 1.0))
    except Exception as exc:
        _LOG.debug("OpenAI compat discovery skipped: %s", exc)
        compat_eps = []

    freellmapi_running = any(getattr(ep, "name", "") == "freellmapi_local" for ep in compat_eps)
    compat_names = [str(getattr(ep, "name", "")) for ep in compat_eps]

    if freellmapi_running:
        recommended = "freellmapi_failover"
    elif has_gemini:
        recommended = "gemini_api"
    elif compat_names:
        recommended = "openai_compat_failover"
    elif ollama_running and ollama_models:
        recommended = "ollama"
    else:
        recommended = "deterministic_offline_fallback"

    return {
        "gemini_api_ready": has_gemini,
        "freellmapi_running": freellmapi_running,
        "openai_compat_providers": compat_names,
        "ollama_cli_path": ollama_cli,
        "ollama_running": ollama_running,
        "ollama_models": ollama_models,
        "recommended_backend": recommended,
        "layer0_protected_count": len(IMMUTABLE_LAYER0_RELPATHS),
    }


class LiveLLMHarnessProposer:
    """Genera propuestas estructuradas desde LLM reales con validación dura de Capa 0, BPE y Aegis."""

    def __init__(
        self,
        provider: str = "auto",
        model_name: Optional[str] = None,
        max_tokens_budget: int = 24000,
        llm_callable: Optional[Callable[[str, str], str]] = None,
    ) -> None:
        self.provider = str(provider or "auto").strip().lower()
        self.model_name = model_name
        self.max_tokens_budget = max(512, int(max_tokens_budget))
        self.llm_callable = llm_callable
        self.blocked_layer0_attempts = 0
        self.rejected_proposals = 0
        self.accepted_proposals = 0
        self.calls_count = 0
        self.last_backend_used = "uninitialized"

    @staticmethod
    def _extract_json_object(raw_text: str) -> Optional[Dict[str, Any]]:
        """Extrae el primer objeto JSON válido incluso envuelto en bloques ```json o texto libre."""
        text = str(raw_text or "").strip()
        if not text:
            return None

        candidates_to_try: List[str] = []
        for match in _FENCE_RE.finditer(text):
            inner = match.group(1).strip()
            if inner:
                candidates_to_try.append(inner)
        candidates_to_try.append(text)

        decoder = json.JSONDecoder()
        for chunk in candidates_to_try:
            try:
                parsed = json.loads(chunk)
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError as exc:
                _LOG.debug("Full JSON parse fallback: %s", exc)
            idx = 0
            for _step in range(max(1, len(chunk) + 1)):
                brace_pos = chunk.find("{", idx)
                if brace_pos < 0:
                    break
                try:
                    obj, _end = decoder.raw_decode(chunk[brace_pos:])
                    if isinstance(obj, dict):
                        return obj
                except json.JSONDecodeError as exc:
                    _LOG.debug("Fragment JSON decode skipped at %d: %s", brace_pos, exc)
                idx = brace_pos + 1
        return None

    def _invoke_backend(
        self,
        system_prompt: str,
        user_prompt: str,
        tier: str = "TIER_2",
    ) -> Tuple[str, str]:
        combined_prompt = f"{system_prompt}\n\n{user_prompt}".strip()
        if self.llm_callable is not None:
            self.calls_count += 1
            self.last_backend_used = "custom_callable"
            try:
                return str(self.llm_callable(system_prompt, user_prompt) or ""), "custom_callable"
            except Exception as exc:
                _LOG.warning("custom llm_callable failed safely: %s", exc)
                return "", "custom_callable_error"

        if self.provider in ("auto", "failover", "freellmapi"):
            try:
                from aleph_core.router.llm_adapter import (
                    MultiProviderFailoverPool,
                    discover_openai_compat_endpoints,
                )

                compat_eps = discover_openai_compat_endpoints(probe_local_timeout=1.0)
                if compat_eps:
                    pool_res = MultiProviderFailoverPool(compat_eps).chat_completion(system_prompt, user_prompt)
                    self.calls_count += 1
                    if pool_res.get("ok"):
                        self.last_backend_used = f"failover:{pool_res.get('provider', 'compat')}"
                        return str(pool_res.get("content") or ""), self.last_backend_used
            except Exception as exc:
                _LOG.warning("MultiProviderFailoverPool fallback cleanly: %s", exc)

        probe = detect_live_llm_backends(timeout_sec=1.5)
        use_gemini = (self.provider == "gemini") or (
            self.provider == "auto" and bool(probe.get("gemini_api_ready"))
        )
        if use_gemini and probe.get("gemini_api_ready"):
            from aleph_core.router.llm_adapter import Gemini4AsymmetricAdapter

            adapter = Gemini4AsymmetricAdapter(
                session_token_budget=self.max_tokens_budget,
                provider_mode="https_api",
            )
            self.calls_count += 1
            self.last_backend_used = "gemini_api"
            try:
                rec = adapter.execute_node("live_proposer", combined_prompt, forced_tier=tier)
                return str(rec.output_text or ""), "gemini_api"
            except Exception as exc:
                _LOG.warning("Gemini4AsymmetricAdapter live call failed: %s", exc)
                return "", "gemini_api_error"

        use_ollama = (self.provider == "ollama") or (
            self.provider == "auto" and bool(probe.get("ollama_running")) and bool(probe.get("ollama_models"))
        )
        ollama_models = list(probe.get("ollama_models") or [])
        if use_ollama and probe.get("ollama_running") and ollama_models:
            target_model = self.model_name or str(ollama_models[0])
            req_body = json.dumps({
                "model": target_model,
                "prompt": combined_prompt,
                "stream": False,
                "format": "json",
            }).encode("utf-8")
            req = urllib.request.Request(
                "http://127.0.0.1:11434/api/generate",
                data=req_body,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            self.calls_count += 1
            self.last_backend_used = f"ollama:{target_model}"
            try:
                with urllib.request.urlopen(req, timeout=60) as resp:
                    resp_obj = json.loads(resp.read().decode("utf-8", errors="replace"))
                    return str(resp_obj.get("response", "")), self.last_backend_used
            except Exception as exc:
                _LOG.warning("Ollama live call failed for model %s: %s", target_model, exc)
                return "", "ollama_error"

        self.last_backend_used = "deterministic_offline_fallback"
        return "", "deterministic_offline_fallback"

    def _validate_edits_safely(
        self,
        edits: List[SurfaceEdit],
        repo_root: str,
        max_surfaces: int,
    ) -> Tuple[bool, str]:
        if not edits:
            return False, "EMPTY_EDITS"
        unique_surfaces = {e.surface for e in edits}
        if len(unique_surfaces) > max(1, int(max_surfaces)):
            return False, f"MODULAR_CAP_EXCEEDED: {len(unique_surfaces)} > {max_surfaces}"

        for edit in edits:
            if not edit.relpath or not isinstance(edit.new_content, str):
                return False, "INVALID_EDIT_FIELDS"
            try:
                assert_mutable_surface(edit.relpath, repo_root)
            except ImmutableBoundaryViolation as exc:
                self.blocked_layer0_attempts += 1
                _LOG.warning("Blocked LLM hallucination targeting Layer 0 '%s': %s", edit.relpath, exc)
                return False, f"LAYER0_BLOCKED: {exc}"

            try:
                HarnessManifest8.validate_edit_plan([edit], repo_root, max_surfaces=max_surfaces)
            except Exception as exc:
                return False, f"MANIFEST_VALIDATION_FAILED: {exc}"

            aegis_rep = AegisShield.scan_text(edit.new_content)
            if not aegis_rep.safe:
                return False, f"AEGIS_BLOCKED: {[f.rule_id for f in aegis_rep.findings[:3]]}"

            if edit.relpath.lower().endswith(".py"):
                try:
                    ast.parse(edit.new_content)
                except SyntaxError as exc:
                    return False, f"PYTHON_SYNTAX_ERROR: L{exc.lineno}:{exc.msg}"
        return True, "OK"

    def _parse_and_filter_candidates(
        self,
        raw_text: str,
        repo_root: str,
        max_surfaces: int,
    ) -> List[HarnessCandidate]:
        data = self._extract_json_object(raw_text)
        if data is None:
            self.rejected_proposals += 1
            _LOG.warning("LiveLLMHarnessProposer rejected malformed JSON output.")
            return []

        raw_list = data.get("candidates")
        if not isinstance(raw_list, list):
            if "edits" in data and "cand_id" in data:
                raw_list = [data]
            else:
                self.rejected_proposals += 1
                _LOG.warning("LiveLLMHarnessProposer JSON missing 'candidates' list.")
                return []

        valid: List[HarnessCandidate] = []
        for idx, item in enumerate(raw_list):
            if not isinstance(item, dict):
                self.rejected_proposals += 1
                continue
            cand_id = str(item.get("cand_id") or f"cand_{idx + 1}").strip()
            scope = str(item.get("scope") or "general").strip()
            hypothesis = str(item.get("hypothesis") or "").strip()
            raw_edits = item.get("edits")
            if not cand_id or not hypothesis or not isinstance(raw_edits, list) or not raw_edits:
                self.rejected_proposals += 1
                continue

            edits: List[SurfaceEdit] = []
            malformed_edit = False
            for raw_e in raw_edits:
                if not isinstance(raw_e, dict):
                    malformed_edit = True
                    break
                surface = str(raw_e.get("surface") or "").strip()
                relpath = str(raw_e.get("relpath") or "").strip()
                new_content = raw_e.get("new_content")
                rationale = str(raw_e.get("rationale") or "").strip()
                if not surface or not relpath or not isinstance(new_content, str):
                    malformed_edit = True
                    break
                edits.append(
                    SurfaceEdit(
                        surface=surface,
                        relpath=relpath,
                        new_content=new_content,
                        rationale=rationale,
                    )
                )

            if malformed_edit:
                self.rejected_proposals += 1
                continue

            ok, reason = self._validate_edits_safely(edits, repo_root, max_surfaces=max_surfaces)
            if not ok:
                self.rejected_proposals += 1
                _LOG.warning("Rejected LLM HarnessCandidate '%s': %s", cand_id, reason)
                continue

            self.accepted_proposals += 1
            valid.append(
                HarnessCandidate(
                    cand_id=cand_id,
                    scope=scope if scope in ("general", "domain") else "general",
                    hypothesis=hypothesis,
                    edits=edits,
                )
            )
        return valid

    def make_ratchet_proposer(
        self,
        repo_root: str,
        target_file: str,
    ) -> Callable[[RatchetContext], Optional[Proposal]]:
        """Construye un proposer compatible con AutoResearchRatchet.run(...)."""
        abs_root = str(repo_root)

        def _propose(ctx: RatchetContext) -> Optional[Proposal]:
            try:
                assert_mutable_surface(target_file, abs_root)
            except ImmutableBoundaryViolation as exc:
                self.blocked_layer0_attempts += 1
                self.rejected_proposals += 1
                _LOG.warning("Ratchet target violates Layer 0 boundary: %s", exc)
                return None

            sys_prompt = (
                "You are an autonomous code optimization engine. Return ONLY valid JSON with keys: "
                '{"hypothesis": str, "strategy_family": str, "new_content": str}.'
            )
            recent_txt = json.dumps(ctx.recent_history[-4:], ensure_ascii=False, default=str)
            user_prompt = (
                f"Target file: {target_file}\n"
                f"Iteration: {ctx.iteration} | Mode: {ctx.mode}\n"
                f"Baseline metric: {ctx.baseline_metric} | Best metric: {ctx.best_metric}\n"
                f"Forbidden recent strategy families: {ctx.forbidden_recent_families}\n"
                f"Program instructions:\n{ctx.program_md}\n\n"
                f"Recent history:\n{recent_txt}\n\n"
                f"Current code:\n```python\n{ctx.current_code}\n```\n"
            )
            raw_out, _backend = self._invoke_backend(sys_prompt, user_prompt, tier="TIER_2")
            parsed = self._extract_json_object(raw_out)
            if parsed is None:
                self.rejected_proposals += 1
                return None

            hypothesis = str(parsed.get("hypothesis") or "").strip()
            family = str(parsed.get("strategy_family") or "").strip()
            new_content = parsed.get("new_content")
            if not hypothesis or not family or not isinstance(new_content, str) or not new_content.strip():
                self.rejected_proposals += 1
                return None

            aegis_rep = AegisShield.scan_text(new_content)
            if not aegis_rep.safe:
                self.rejected_proposals += 1
                _LOG.warning("AegisShield rejected ratchet LLM proposal: %s", aegis_rep.findings[:2])
                return None

            if target_file.lower().endswith(".py"):
                try:
                    ast.parse(new_content)
                except SyntaxError as exc:
                    self.rejected_proposals += 1
                    _LOG.warning("SyntaxError in ratchet LLM proposal: L%s:%s", exc.lineno, exc.msg)
                    return None

            self.accepted_proposals += 1
            return Proposal(
                hypothesis=hypothesis,
                strategy_family=family,
                new_content=new_content,
            )

        return _propose

    def make_harness2_proposer(
        self,
        repo_root: str,
        max_surfaces: int = 2,
    ) -> Callable[[Dict[str, Any], MetaHarnessTraceStore, List[Dict[str, Any]], Optional[Dict[str, Any]]], List[HarnessCandidate]]:
        """Construye `proposer_fn` compatible con Harness2RecursiveEngine.run_propose_probe_compose."""
        abs_root = str(repo_root)
        cap = max(1, int(max_surfaces))

        def _propose(
            task_spec: Dict[str, Any],
            trace_store: MetaHarnessTraceStore,
            library: List[Dict[str, Any]],
            tt_si: Optional[Dict[str, Any]],
        ) -> List[HarnessCandidate]:
            sys_prompt = (
                "You are El Aleph Harness2 Proposer. Output ONLY valid JSON: "
                '{"candidates": [{"cand_id": str, "scope": "general"|"domain", "hypothesis": str, '
                '"edits": [{"surface": str, "relpath": str, "new_content": str, "rationale": str}]}]}. '
                f"Edit at most {cap} surfaces and NEVER touch Layer 0 security files."
            )
            prior_hits = trace_store.search_raw_traces(r"ERROR|FAIL|Exception", max_hits=5)
            user_prompt = json.dumps(
                {
                    "task_spec": task_spec,
                    "editable_surfaces": sorted(EDITABLE_HARNESS_SURFACES.keys()),
                    "library_size": len(library),
                    "tt_si_calibration": tt_si,
                    "recent_raw_trace_hits": prior_hits[:5],
                },
                ensure_ascii=False,
                default=str,
            )
            raw_out, _backend = self._invoke_backend(sys_prompt, user_prompt, tier="TIER_3")
            return self._parse_and_filter_candidates(raw_out, abs_root, max_surfaces=cap)

        return _propose

    def make_harness2_refiner(
        self,
        repo_root: str,
        max_surfaces: int = 2,
    ) -> Callable[[HarnessCandidate, List[Dict[str, Any]], Dict[str, Any], MetaHarnessTraceStore], List[HarnessCandidate]]:
        """Construye `refine_fn` secuencial leyendo trazas crudas reales desde MetaHarnessTraceStore."""
        abs_root = str(repo_root)
        cap = max(1, int(max_surfaces))

        def _refine(
            first_cand: HarnessCandidate,
            err_hits: List[Dict[str, Any]],
            task_spec: Dict[str, Any],
            trace_store: MetaHarnessTraceStore,
        ) -> List[HarnessCandidate]:
            live_hits = list(err_hits) if err_hits else trace_store.search_raw_traces(r"ERROR|FAIL|Exception", max_hits=6)
            sys_prompt = (
                "You are El Aleph Harness2 Sequential Refiner. Inspect raw trace errors and propose refined JSON: "
                '{"candidates": [{"cand_id": str, "scope": "general"|"domain", "hypothesis": str, '
                '"edits": [{"surface": str, "relpath": str, "new_content": str, "rationale": str}]}]}.'
            )
            user_prompt = json.dumps(
                {
                    "previous_cand_id": first_cand.cand_id,
                    "previous_hypothesis": first_cand.hypothesis,
                    "task_spec": task_spec,
                    "raw_trace_hits": live_hits[:8],
                    "max_surfaces": cap,
                },
                ensure_ascii=False,
                default=str,
            )
            raw_out, _backend = self._invoke_backend(sys_prompt, user_prompt, tier="TIER_3")
            return self._parse_and_filter_candidates(raw_out, abs_root, max_surfaces=cap)

        return _refine
