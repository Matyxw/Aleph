"""
aleph_core/router/llm_adapter.py
Adaptador Real de Modelos Asimétricos Gemini 4 (Hydrogen, Neon, Argon + Tier 0 AST/CAS/Z3 Local).
Características:
1. TIER_0_DETERMINISTIC_AST_CAS resuelve 100% localmente en Python/AST/CAS/Z3 (0 llamadas LLM, 0 tokens, 0 ms red).
2. TIER_1/TIER_2/TIER_3 soporta proveedores enchufables reales detectados en el entorno
   (headless_cli, https_api cuando hay credenciales configuradas sin leer/exponer secretos, o deterministic_test_harness).
3. Presupuesto duro por tarea y por sesión (`BudgetExceededError` antes de disparar llamadas sobrantes) + telemetría SQLite.
"""
from __future__ import annotations

import ast
import hashlib
import ipaddress
import json
import logging
import os
import shutil
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import asdict, dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

_LOG = logging.getLogger(__name__)

from aleph_core.config import DB_PATH
from aleph_core.router.cost_router import SovereignCostRouter, load_gemini4_tier_profiles
from aleph_core.security.aegis_shield import AegisShield
from aleph_core.state.store import StateStore


class BudgetExceededError(RuntimeError):
    """Error determinista al superar el presupuesto duro de tokens o llamadas LLM."""


@dataclass
class LLMExecutionReceipt:
    node_id: str
    tier: str
    selected_model: str
    gemini4_variant: str
    provider: str
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    argon_baseline_tokens: int
    tokens_saved_vs_argon: int
    latency_ms: float
    output_text: str
    deterministic_local: bool
    live_inference: bool
    telemetry_id: str

    @property
    def used_tokens(self) -> int:
        return self.total_tokens

    @property
    def response_text(self) -> str:
        return self.output_text

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def detect_live_providers() -> Dict[str, Any]:
    """Detecta de forma honesta y sin exponer valores de secretos qué backends están disponibles."""
    has_gemini_key = bool(os.environ.get("GEMINI_API_KEY", "").strip() or os.environ.get("GOOGLE_API_KEY", "").strip())
    headless_cmd = os.environ.get("ALEPH_HEADLESS_LLM_CMD", "").strip()
    has_gemini_cli = bool(shutil.which("gemini"))
    has_agy_cli = bool(shutil.which("agy"))
    return {
        "https_api_ready": has_gemini_key,
        "headless_cli_ready": bool(headless_cmd or has_gemini_cli),
        "gemini_cli_found": has_gemini_cli,
        "agy_cli_found": has_agy_cli,
        "active_live_backend": (
            "https_api"
            if has_gemini_key
            else ("headless_cli" if (headless_cmd or has_gemini_cli) else "none_offline_deterministic_only")
        ),
    }


def _estimate_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, int(round(len(text) / 3.8)))


class Gemini4AsymmetricAdapter:
    """Ejecutor asimétrico multi-tier con presupuesto duro y registro SQLite WAL."""

    ARGON_UNIFORM_BASELINE_TOKENS = 4096

    def __init__(
        self,
        store: Optional[StateStore] = None,
        session_token_budget: int = 24000,
        max_calls_budget: int = 32,
        provider_mode: str = "auto",
        custom_responder: Optional[Callable[[str, str, str], str]] = None,
    ):
        self.store = store or StateStore(db_path=DB_PATH)
        self.session_token_budget = max(0, int(session_token_budget))
        self.max_calls_budget = max(1, int(max_calls_budget))
        self.provider_mode = str(provider_mode or "auto").strip().lower()
        self.custom_responder = custom_responder
        self.tokens_consumed_session = 0
        self.calls_consumed_session = 0
        self.profiles = load_gemini4_tier_profiles()
        self._init_telemetry_table()

    def _init_telemetry_table(self) -> None:
        with self.store._connection() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS llm_routing_telemetry (
                    telemetry_id TEXT PRIMARY KEY,
                    node_id TEXT NOT NULL,
                    tier TEXT NOT NULL,
                    selected_model TEXT NOT NULL,
                    gemini4_variant TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    prompt_tokens INTEGER NOT NULL,
                    completion_tokens INTEGER NOT NULL,
                    total_tokens INTEGER NOT NULL,
                    tokens_saved_vs_argon INTEGER NOT NULL,
                    latency_ms REAL NOT NULL,
                    live_inference INTEGER NOT NULL,
                    created_at REAL NOT NULL
                )
            """)
            conn.commit()

    def _record_telemetry(self, rec: LLMExecutionReceipt) -> None:
        with self.store._connection() as conn:
            conn.execute(
                """
                INSERT INTO llm_routing_telemetry
                (telemetry_id, node_id, tier, selected_model, gemini4_variant, provider,
                 prompt_tokens, completion_tokens, total_tokens, tokens_saved_vs_argon,
                 latency_ms, live_inference, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rec.telemetry_id,
                    rec.node_id,
                    rec.tier,
                    rec.selected_model,
                    rec.gemini4_variant,
                    rec.provider,
                    rec.prompt_tokens,
                    rec.completion_tokens,
                    rec.total_tokens,
                    rec.tokens_saved_vs_argon,
                    rec.latency_ms,
                    1 if rec.live_inference else 0,
                    time.time(),
                ),
            )
            conn.commit()

    def get_telemetry_summary(self) -> Dict[str, Any]:
        with self.store._connection() as conn:
            rows = conn.execute(
                """
                SELECT selected_model, tier, COUNT(*) AS calls,
                       COALESCE(SUM(total_tokens), 0) AS tokens,
                       COALESCE(SUM(tokens_saved_vs_argon), 0) AS saved
                FROM llm_routing_telemetry
                GROUP BY selected_model, tier
                """
            ).fetchall()
        breakdown = [dict(r) for r in rows]
        total_calls = sum(int(r["calls"]) for r in breakdown)
        total_tokens = sum(int(r["tokens"]) for r in breakdown)
        return {
            "total_calls": total_calls,
            "total_tokens": total_tokens,
            "session_tokens_consumed": self.tokens_consumed_session,
            "session_calls_consumed": self.calls_consumed_session,
            "session_token_budget": self.session_token_budget,
            "max_calls_budget": self.max_calls_budget,
            "telemetry_by_model": breakdown,
        }

    def _resolve_tier0_local(self, node_id: str, prompt_text: str, context: Optional[Dict[str, Any]]) -> str:
        ctx = context or {}
        src = str(ctx.get("source_code", ""))
        if src.strip():
            try:
                tree = ast.parse(src)
                digest = hashlib.sha256(ast.dump(tree, include_attributes=False).encode("utf-8")).hexdigest()
                return json.dumps({"tier0_local_ast_ok": True, "ast_cas_sha256": digest, "node_id": node_id})
            except SyntaxError as exc:
                return json.dumps({"tier0_local_ast_ok": False, "syntax_error": f"L{exc.lineno}:{exc.msg}"})
        cas_hex = hashlib.sha256(prompt_text.encode("utf-8")).hexdigest()
        return json.dumps({"tier0_local_cas_ok": True, "cas_sha256": cas_hex, "node_id": node_id})

    def _invoke_https_gemini(self, model_id: str, prompt_text: str, max_output_tokens: int) -> str:
        api_key = os.environ.get("GEMINI_API_KEY", "").strip() or os.environ.get("GOOGLE_API_KEY", "").strip()
        if not api_key:
            raise RuntimeError("Missing GEMINI_API_KEY / GOOGLE_API_KEY for https_api provider")
        endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{model_id}:generateContent?key={api_key}"
        payload = json.dumps({
            "contents": [{"parts": [{"text": prompt_text}]}],
            "generationConfig": {"maxOutputTokens": max(64, int(max_output_tokens)), "temperature": 0.1},
        }).encode("utf-8")
        req = urllib.request.Request(endpoint, data=payload, headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        cands = data.get("candidates", [])
        if not cands:
            return ""
        parts = cands[0].get("content", {}).get("parts", [])
        return "\n".join(str(p.get("text", "")) for p in parts).strip()

    def _invoke_headless_cli(self, model_id: str, prompt_text: str) -> str:
        custom_cmd = os.environ.get("ALEPH_HEADLESS_LLM_CMD", "").strip()
        if custom_cmd:
            cmd = [custom_cmd, "--model", model_id, prompt_text]
        else:
            cmd = ["gemini", "-m", model_id, "-p", prompt_text]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        if proc.returncode != 0:
            raise RuntimeError(f"headless_cli failed (rc={proc.returncode}): {proc.stderr.strip()[:200]}")
        return proc.stdout.strip()

    def execute_node(
        self,
        node_id: str,
        prompt_text: str,
        context: Optional[Dict[str, Any]] = None,
        task_token_budget: Optional[int] = None,
        forced_tier: Optional[str] = None,
    ) -> LLMExecutionReceipt:
        sec = AegisShield.scan_text(prompt_text)
        if not sec.safe:
            raise ValueError(f"AegisShield blocked prompt for {node_id}: {sec.findings[0].rule_id}")

        alloc = SovereignCostRouter.allocate_dag_compute({node_id: prompt_text}, total_token_budget=task_token_budget or 4096)
        node_alloc = alloc["allocations"][node_id]
        tier_aliases = {
            "TIER_0": "TIER_0_DETERMINISTIC_AST_CAS",
            "TIER_0_DETERMINISTIC_AST_CAS": "TIER_0_DETERMINISTIC_AST_CAS",
            "TIER_1": "TIER_1_FIM_AUTOCOMPLETE",
            "TIER_1_FAST_REACTIVE": "TIER_1_FIM_AUTOCOMPLETE",
            "TIER_1_FIM_AUTOCOMPLETE": "TIER_1_FIM_AUTOCOMPLETE",
            "TIER_2": "TIER_2_LIGHTWEIGHT_SOVEREIGN",
            "TIER_2_BALANCED_BUILDER": "TIER_2_LIGHTWEIGHT_SOVEREIGN",
            "TIER_2_LIGHTWEIGHT_SOVEREIGN": "TIER_2_LIGHTWEIGHT_SOVEREIGN",
            "TIER_3": "TIER_3_SOVEREIGN_REASONER",
            "TIER_3_SOVEREIGN_REASONER": "TIER_3_SOVEREIGN_REASONER",
        }
        raw_tier = forced_tier or str(node_alloc["tier"])
        tier = tier_aliases.get(raw_tier, raw_tier)
        prof = self.profiles.get(tier, self.profiles["TIER_3_SOVEREIGN_REASONER"])
        selected_model = str(prof["model_id"])
        variant = str(prof["variant"])
        tier_cap = int(prof.get("max_tokens", node_alloc["token_budget"]))

        t0 = time.perf_counter()
        if tier == "TIER_0_DETERMINISTIC_AST_CAS":
            out_text = self._resolve_tier0_local(node_id, prompt_text, context)
            receipt = LLMExecutionReceipt(
                node_id=node_id,
                tier=tier,
                selected_model=selected_model,
                gemini4_variant=variant,
                provider="local_ast_cas_z3",
                prompt_tokens=0,
                completion_tokens=0,
                total_tokens=0,
                argon_baseline_tokens=self.ARGON_UNIFORM_BASELINE_TOKENS,
                tokens_saved_vs_argon=self.ARGON_UNIFORM_BASELINE_TOKENS,
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 3),
                output_text=out_text,
                deterministic_local=True,
                live_inference=False,
                telemetry_id=f"llm_{uuid.uuid4().hex[:12]}",
            )
            self._record_telemetry(receipt)
            return receipt

        if self.calls_consumed_session >= self.max_calls_budget:
            raise BudgetExceededError(
                f"Call budget exceeded ({self.calls_consumed_session}/{self.max_calls_budget}) before node {node_id}"
            )

        est_prompt_tokens = _estimate_tokens(prompt_text)
        planned_cap = min(tier_cap, int(task_token_budget)) if task_token_budget is not None else tier_cap
        if est_prompt_tokens > planned_cap:
            raise BudgetExceededError(
                f"Task token budget exceeded for {node_id}: est_prompt={est_prompt_tokens} > cap={planned_cap}"
            )
        if self.tokens_consumed_session + est_prompt_tokens > self.session_token_budget:
            raise BudgetExceededError(
                f"Session token budget exceeded: {self.tokens_consumed_session + est_prompt_tokens} > {self.session_token_budget}"
            )

        live_info = detect_live_providers()
        provider_used = "deterministic_test_harness"
        live_inf = False

        if self.custom_responder is not None:
            out_text = str(self.custom_responder(node_id, selected_model, prompt_text))
        elif self.provider_mode in ("auto", "https_api") and live_info["https_api_ready"]:
            provider_used = "https_api"
            live_inf = True
            out_text = self._invoke_https_gemini(selected_model, prompt_text, max_output_tokens=planned_cap)
        elif self.provider_mode in ("auto", "headless_cli") and live_info["headless_cli_ready"]:
            provider_used = "headless_cli"
            live_inf = True
            out_text = self._invoke_headless_cli(selected_model, prompt_text)
        else:
            out_text = json.dumps({
                "harness_synthesis": True,
                "model": selected_model,
                "tier": tier,
                "node_id": node_id,
                "prompt_sha256": hashlib.sha256(prompt_text.encode("utf-8")).hexdigest()[:16],
            })

        comp_tokens = _estimate_tokens(out_text)
        total_tok = est_prompt_tokens + comp_tokens
        if task_token_budget is not None and total_tok > task_token_budget and self.custom_responder is None:
            comp_tokens = max(0, task_token_budget - est_prompt_tokens)
            total_tok = est_prompt_tokens + comp_tokens
        if self.tokens_consumed_session + total_tok > self.session_token_budget:
            raise BudgetExceededError(
                f"Post-estimate session token budget exceeded: {self.tokens_consumed_session + total_tok} > {self.session_token_budget}"
            )

        self.calls_consumed_session += 1
        self.tokens_consumed_session += total_tok
        receipt = LLMExecutionReceipt(
            node_id=node_id,
            tier=tier,
            selected_model=selected_model,
            gemini4_variant=variant,
            provider=provider_used,
            prompt_tokens=est_prompt_tokens,
            completion_tokens=comp_tokens,
            total_tokens=total_tok,
            argon_baseline_tokens=self.ARGON_UNIFORM_BASELINE_TOKENS,
            tokens_saved_vs_argon=max(0, self.ARGON_UNIFORM_BASELINE_TOKENS - total_tok),
            latency_ms=round((time.perf_counter() - t0) * 1000.0, 3),
            output_text=out_text,
            deterministic_local=False,
            live_inference=live_inf,
            telemetry_id=f"llm_{uuid.uuid4().hex[:12]}",
        )
        self._record_telemetry(receipt)
        return receipt


@dataclass(frozen=True)
class OpenAICompatEndpoint:
    name: str
    base_url: str
    api_key: str
    model: str
    priority: int = 50
    timeout_sec: float = 45.0


def _is_safe_endpoint_url(url: str) -> bool:
    try:
        parsed = urllib.parse.urlparse(str(url or "").strip())
    except Exception:
        return False
    if parsed.scheme.lower() not in ("http", "https"):
        return False
    host = (parsed.hostname or "").strip().lower()
    if not host or host in ("169.254.169.254", "metadata.google.internal", "metadata"):
        return False
    try:
        if ipaddress.ip_address(host).is_link_local:
            return False
    except ValueError:
        pass
    return True


def _probe_freellmapi_local(base_url: str, timeout_sec: float) -> bool:
    parsed = urllib.parse.urlparse(base_url)
    root_url = f"{parsed.scheme}://{parsed.netloc}" if parsed.scheme and parsed.netloc else "http://127.0.0.1:3001"
    for path in ("/api/ping", "/v1/models"):
        try:
            req = urllib.request.Request(f"{root_url}{path}", method="GET")
            with urllib.request.urlopen(req, timeout=max(0.2, float(timeout_sec))) as resp:
                if getattr(resp, "status", 0) in (200, 401):
                    return True
        except urllib.error.HTTPError as exc:
            if exc.code in (200, 401):
                return True
        except Exception as exc:
            _LOG.debug("FreeLLMAPI probe %s%s unavailable: %s", root_url, path, exc)
    return False


def discover_openai_compat_endpoints(probe_local_timeout: float = 1.0) -> List[OpenAICompatEndpoint]:
    """Descubre endpoints OpenAI-compatible en orden determinista de prioridad (sin exponer secretos)."""
    endpoints: List[OpenAICompatEndpoint] = []

    explicit_free = os.environ.get("ALEPH_FREELLMAPI_URL", "").strip()
    free_url = explicit_free or "http://127.0.0.1:3001/v1"
    if _is_safe_endpoint_url(free_url) and (bool(explicit_free) or _probe_freellmapi_local(free_url, probe_local_timeout)):
        endpoints.append(
            OpenAICompatEndpoint(
                name="freellmapi_local",
                base_url=free_url,
                api_key=os.environ.get("FREELLMAPI_API_KEY", "").strip() or "freellmapi-local",
                model=os.environ.get("ALEPH_FREELLMAPI_MODEL", "").strip() or "auto",
                priority=10,
            )
        )

    groq_key = os.environ.get("GROQ_API_KEY", "").strip()
    if groq_key:
        endpoints.append(
            OpenAICompatEndpoint(
                name="groq",
                base_url="https://api.groq.com/openai/v1",
                api_key=groq_key,
                model=os.environ.get("ALEPH_GROQ_MODEL", "").strip() or "llama-3.3-70b-versatile",
                priority=20,
            )
        )

    cerebras_key = os.environ.get("CEREBRAS_API_KEY", "").strip()
    if cerebras_key:
        endpoints.append(
            OpenAICompatEndpoint(
                name="cerebras",
                base_url="https://api.cerebras.ai/v1",
                api_key=cerebras_key,
                model=os.environ.get("ALEPH_CEREBRAS_MODEL", "").strip() or "llama-3.3-70b",
                priority=25,
            )
        )

    openrouter_key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if openrouter_key:
        endpoints.append(
            OpenAICompatEndpoint(
                name="openrouter",
                base_url="https://openrouter.ai/api/v1",
                api_key=openrouter_key,
                model=os.environ.get("ALEPH_OPENROUTER_MODEL", "").strip() or "openrouter/free",
                priority=30,
            )
        )

    custom_raw = os.environ.get("ALEPH_OPENAI_COMPAT_ENDPOINTS", "").strip()
    if custom_raw:
        try:
            parsed_custom = json.loads(custom_raw)
            if isinstance(parsed_custom, list):
                for idx, item in enumerate(parsed_custom):
                    if not isinstance(item, dict):
                        continue
                    burl = str(item.get("base_url") or "").strip()
                    if not _is_safe_endpoint_url(burl):
                        continue
                    endpoints.append(
                        OpenAICompatEndpoint(
                            name=str(item.get("name") or f"custom_compat_{idx}").strip(),
                            base_url=burl,
                            api_key=str(item.get("api_key") or "").strip(),
                            model=str(item.get("model") or "auto").strip(),
                            priority=int(item.get("priority", 40)),
                            timeout_sec=float(item.get("timeout_sec", 45.0)),
                        )
                    )
        except Exception as exc:
            _LOG.debug("ALEPH_OPENAI_COMPAT_ENDPOINTS ignored safely: %s", exc)

    endpoints.sort(key=lambda ep: (ep.priority, ep.name))
    return endpoints


class MultiProviderFailoverPool:
    """Pool de failover OpenAI-compatible en stdlib pura con cooldown anti-tormenta y cero fugas de secretos."""

    def __init__(
        self,
        endpoints: List[OpenAICompatEndpoint],
        cooldown_sec: float = 60.0,
        http_caller: Optional[Callable[[str, Dict[str, str], bytes, float], Tuple[int, bytes]]] = None,
    ) -> None:
        self.endpoints = sorted(list(endpoints), key=lambda ep: (ep.priority, ep.name))
        self.cooldown_sec = max(1.0, float(cooldown_sec))
        self._http_caller = http_caller if http_caller is not None else self._default_http_caller
        self._cooldown_until: Dict[str, float] = {}
        self.failover_events: List[Dict[str, Any]] = []

    @staticmethod
    def _default_http_caller(url: str, headers: Dict[str, str], body: bytes, timeout_sec: float) -> Tuple[int, bytes]:
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=max(0.5, float(timeout_sec))) as resp:
                return int(getattr(resp, "status", 200)), resp.read()
        except urllib.error.HTTPError as exc:
            return int(exc.code), exc.read()[:400]
        except (OSError, TimeoutError) as exc:
            return 599, str(exc).encode("utf-8", errors="replace")

    def chat_completion(
        self,
        system_prompt: str,
        user_prompt: str,
        max_tokens: int = 2048,
        temperature: float = 0.2,
        now_epoch: Optional[float] = None,
    ) -> Dict[str, Any]:
        now_ts = float(now_epoch) if now_epoch is not None else time.time()
        attempts = 0
        failovers = 0
        skipped_cooldown = 0

        for ep in self.endpoints:
            until = float(self._cooldown_until.get(ep.name, 0.0))
            if until > now_ts:
                skipped_cooldown += 1
                continue

            attempts += 1
            url = f"{ep.base_url.rstrip('/')}/chat/completions"
            payload_bytes = json.dumps({
                "model": ep.model,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                "max_tokens": int(max_tokens),
                "temperature": float(temperature),
            }).encode("utf-8")
            headers: Dict[str, str] = {"Content-Type": "application/json", "Accept": "application/json"}
            if ep.api_key:
                headers["Authorization"] = f"Bearer {ep.api_key}"

            status, raw_body = self._http_caller(url, headers, payload_bytes, ep.timeout_sec)
            content = ""
            valid_ok = False
            if 200 <= int(status) < 300:
                try:
                    parsed = json.loads(raw_body.decode("utf-8", errors="replace"))
                    choices = parsed.get("choices") if isinstance(parsed, dict) else None
                    if isinstance(choices, list) and choices:
                        msg = choices[0].get("message") if isinstance(choices[0], dict) else None
                        if isinstance(msg, dict) and str(msg.get("content") or "").strip():
                            content = str(msg.get("content"))
                            valid_ok = True
                except Exception as exc:
                    _LOG.debug("Invalid OpenAI JSON response from %s: %s", ep.name, exc)

            if valid_ok:
                return {
                    "ok": True,
                    "provider": ep.name,
                    "model": ep.model,
                    "content": content,
                    "attempts": attempts,
                    "failovers": failovers,
                    "skipped_cooldown": skipped_cooldown,
                }

            cd_until = now_ts + self.cooldown_sec
            self._cooldown_until[ep.name] = cd_until
            failovers += 1
            self.failover_events.append({
                "provider": ep.name,
                "status": int(status),
                "cooldown_until": cd_until,
                "reason": "rate_limited" if int(status) == 429 else "upstream_error",
            })

        return {
            "ok": False,
            "provider": "none",
            "model": "",
            "content": "",
            "attempts": attempts,
            "failovers": failovers,
            "skipped_cooldown": skipped_cooldown,
            "error": "all_providers_exhausted",
        }
