"""ASGI MCP Remoto grado producción (Spec 2026-07-28: OAuth 2.1, RFC 9728/8707/6750, AegisShield)."""
from __future__ import annotations

import asyncio
from collections import OrderedDict, deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
import datetime as _dt
import hashlib
import hmac
import json
import logging
import os
import re
import threading
import time
from typing import Any, Callable, Deque, Dict, FrozenSet, List, Optional, Tuple
import urllib.parse
import urllib.request

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

_AUDIT_LOG = logging.getLogger("aleph.remote.audit")
_SHELL_CHAIN_RE = re.compile(
    r"(?:(?:&&|\|\||;)\s*(?:cat|ls|sh|bash|zsh|cmd|powershell|pwsh|curl|wget|nc|whoami|id|uname|rm|python3?)\b"
    r"|\bpowershell\s+-e(?:nc(?:odedcommand)?)?\b|\bInvoke-Expression\b|\$\([^)]+\)|`[^`]+`)",
    re.IGNORECASE,
)

STATIC_ANALYSIS_CODE_FIELDS: FrozenSet[str] = frozenset({
    "source_code",
    "sql_text",
    "sql_source",
    "sql",
    "code",
    "original_code",
    "refactored_code",
    "snippet",
    "diff",
    "candidates",
    "candidate_a",
    "candidate_b",
    "python_code",
    "files_map",
    "code_or_plan",
})

REMOTE_SOVEREIGN_SCOPES: Dict[str, str] = {
    "aleph_bitacora_query_hipporag2_ppr": "aleph:read",
    "aleph_bitacora_vault_status_and_telemetry": "aleph:read",
    "aleph_bitacora_enforce_pre_turn_gate": "aleph:audit",
    "aleph_analyze_interprocedural_taint": "aleph:audit",
    "aleph_verify_deep_supabase_rls": "aleph:audit",
    "aleph_verify_and_repair": "aleph:verify",
    "aleph_run_optimality_tournament": "aleph:verify",
    "aleph_prove_omega_continual_self_improvement_hipporag2_titans_zero_forgetting_and_bitacora_vault": "aleph:verify",
}
SCOPES_SUPPORTED: Tuple[str, ...] = ("aleph:read", "aleph:verify", "aleph:audit")
MAX_BODY_BYTES = 512 * 1024


@dataclass
class RemoteMCPConfig:
    canonical_url: str = "http://127.0.0.1:8080/mcp"
    oauth_issuer: str = "https://auth.example.com/"
    oauth_jwks_url: str = "https://auth.example.com/.well-known/jwks.json"
    jwks_ttl_sec: float = 3600.0
    jwks_refresh_cooldown_sec: float = 30.0
    jwks_negative_kid_ttl_sec: float = 60.0
    jwks_max_negative_kids: int = 1024
    auth_mode: str = "oauth2_jwt"
    static_token: str = ""
    allowed_origins: FrozenSet[str] = field(default_factory=frozenset)
    allowed_hosts: FrozenSet[str] = field(default_factory=frozenset)
    max_body_bytes: int = MAX_BODY_BYTES
    rate_limit_rpm: int = 120
    max_workers: int = 4
    tool_timeout_sec: float = 25.0
    jwks_fetcher: Optional[Callable[[str], Dict[str, Any]]] = None

    @classmethod
    def from_env(cls) -> "RemoteMCPConfig":
        raw_orig = os.environ.get("ALEPH_MCP_ALLOWED_ORIGINS", "")
        raw_hosts = os.environ.get("ALEPH_MCP_ALLOWED_HOSTS", "")
        return cls(
            canonical_url=os.environ.get("ALEPH_MCP_CANONICAL_URL", "http://127.0.0.1:8080/mcp").strip(),
            oauth_issuer=os.environ.get("ALEPH_OAUTH_ISSUER", "https://auth.example.com/").strip(),
            oauth_jwks_url=os.environ.get("ALEPH_OAUTH_JWKS_URL", "https://auth.example.com/.well-known/jwks.json").strip(),
            jwks_ttl_sec=max(5.0, float(os.environ.get("ALEPH_OAUTH_JWKS_TTL_SEC", "3600"))),
            jwks_refresh_cooldown_sec=max(0.0, float(os.environ.get("ALEPH_OAUTH_JWKS_REFRESH_COOLDOWN_SEC", "30"))),
            jwks_negative_kid_ttl_sec=max(1.0, float(os.environ.get("ALEPH_OAUTH_JWKS_NEG_KID_TTL_SEC", "60"))),
            jwks_max_negative_kids=max(1, int(os.environ.get("ALEPH_OAUTH_JWKS_MAX_NEG_KIDS", "1024"))),
            auth_mode=os.environ.get("ALEPH_MCP_AUTH_MODE", "oauth2_jwt").strip().lower(),
            static_token=os.environ.get("ALEPH_MCP_STATIC_TOKEN", "").strip(),
            allowed_origins=frozenset(x.strip() for x in raw_orig.split(",") if x.strip()),
            allowed_hosts=frozenset(x.strip().lower() for x in raw_hosts.split(",") if x.strip()),
            max_body_bytes=min(MAX_BODY_BYTES, max(1024, int(os.environ.get("ALEPH_MCP_MAX_BODY_BYTES", str(MAX_BODY_BYTES))))),
            rate_limit_rpm=max(1, int(os.environ.get("ALEPH_MCP_RATE_LIMIT_RPM", "120"))),
            max_workers=max(1, min(16, int(os.environ.get("ALEPH_MCP_MAX_WORKERS", "4")))),
            tool_timeout_sec=max(1.0, float(os.environ.get("ALEPH_MCP_TOOL_TIMEOUT_SEC", "25"))),
        )

    def metadata_url(self) -> str:
        p = urllib.parse.urlsplit(self.canonical_url)
        base = f"{p.scheme}://{p.netloc}" if p.scheme and p.netloc else ""
        return f"{base}/.well-known/oauth-protected-resource/mcp"


class _JWKSVerifier:
    """Caché JWKS thread-safe con cooldown anti-amplificación y caché negativa FIFO/LRU acotada para kids."""

    def __init__(self, cfg: RemoteMCPConfig):
        self.cfg = cfg
        self._lock = threading.Lock()
        self._keys_by_kid: Dict[str, Any] = {}
        self._all_keys: List[Any] = []
        self._fetched_at: float = 0.0
        self._last_refresh_attempt_at: float = 0.0
        self._negative_kids: OrderedDict[str, float] = OrderedDict()

    def _fetch_jwks_unlocked(self, now: float) -> None:
        import jwt as pyjwt

        self._last_refresh_attempt_at = now
        if self.cfg.jwks_fetcher is not None:
            doc = self.cfg.jwks_fetcher(self.cfg.oauth_jwks_url)
        else:
            req = urllib.request.Request(self.cfg.oauth_jwks_url, headers={"User-Agent": "ElAleph-MCP-RS/33.0"})
            with urllib.request.urlopen(req, timeout=8) as resp:
                doc = json.loads(resp.read().decode("utf-8"))
        jwk_set = pyjwt.PyJWKSet.from_dict(doc if isinstance(doc, dict) else {"keys": []})
        if jwk_set.keys:
            self._keys_by_kid = {k.key_id: k.key for k in jwk_set.keys if k.key_id}
            self._all_keys = [k.key for k in jwk_set.keys]
            self._fetched_at = now

    def _remember_negative_kid_unlocked(self, kid: str, now: float) -> None:
        # Purga expirados primero y aplica desalojo FIFO si excede la cota de memoria.
        expired = [k for k, exp_ts in self._negative_kids.items() if now >= exp_ts]
        for k in expired:
            del self._negative_kids[k]
        max_neg = max(1, int(self.cfg.jwks_max_negative_kids))
        if kid in self._negative_kids:
            self._negative_kids.move_to_end(kid)
        self._negative_kids[kid] = now + self.cfg.jwks_negative_kid_ttl_sec
        while len(self._negative_kids) > max_neg:
            self._negative_kids.popitem(last=False)

    def get_signing_key(self, kid: Optional[str]) -> Optional[Any]:
        now = time.monotonic()
        with self._lock:
            cache_valid = self._fetched_at > 0.0 and (now - self._fetched_at) < self.cfg.jwks_ttl_sec
            if not kid:
                if not cache_valid:
                    self._fetch_jwks_unlocked(now)
                return self._all_keys[0] if self._all_keys else None

            if kid in self._keys_by_kid and cache_valid:
                return self._keys_by_kid[kid]

            neg_exp = self._negative_kids.get(kid)
            if neg_exp is not None:
                if now < neg_exp:
                    self._negative_kids.move_to_end(kid)
                    return None
                del self._negative_kids[kid]

            if self._fetched_at > 0.0 and (now - self._last_refresh_attempt_at) < self.cfg.jwks_refresh_cooldown_sec:
                self._remember_negative_kid_unlocked(kid, now)
                return None

            self._fetch_jwks_unlocked(now)
            if kid in self._keys_by_kid:
                self._negative_kids.pop(kid, None)
                return self._keys_by_kid[kid]
            self._remember_negative_kid_unlocked(kid, now)
            return None

    def verify(self, token: str) -> Dict[str, Any]:
        import jwt as pyjwt

        header = pyjwt.get_unverified_header(token)
        kid = header.get("kid")
        alg = str(header.get("alg") or "")
        if alg not in ("RS256", "RS384", "RS512", "ES256", "ES384", "PS256", "EdDSA"):
            raise pyjwt.InvalidAlgorithmError("Disallowed JWT algorithm")

        key = self.get_signing_key(str(kid) if kid else None)
        if key is None:
            raise pyjwt.InvalidTokenError("Unknown or cooled-down signing kid")
        return pyjwt.decode(
            token,
            key=key,
            algorithms=[alg],
            audience=self.cfg.canonical_url,
            issuer=self.cfg.oauth_issuer,
            options={"require": ["exp", "iss", "aud"]},
        )


class _SlidingWindowLimiter:
    """Rate limiter en memoria por identidad o IP."""

    def __init__(self, rpm: int):
        self.rpm, self._lock, self._buckets = max(1, int(rpm)), threading.Lock(), {}  # type: ignore[var-annotated]

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        cutoff = now - 60.0
        with self._lock:
            q: Deque[float] = self._buckets.setdefault(key, deque())
            while q and q[0] < cutoff:
                q.popleft()
            if len(q) >= self.rpm:
                return False
            q.append(now)
            return True


def _extract_scopes(claims: Dict[str, Any]) -> FrozenSet[str]:
    scopes: List[str] = []
    if isinstance(claims.get("scope"), str):
        scopes.extend(s for s in str(claims.get("scope")).split() if s)
    raw_scp = claims.get("scp")
    if isinstance(raw_scp, list):
        scopes.extend(str(s).strip() for s in raw_scp if str(s).strip())
    elif isinstance(raw_scp, str):
        scopes.extend(s for s in raw_scp.split() if s)
    return frozenset(scopes)


def _validate_tool_arguments(tool_name: str, arguments: Any) -> Tuple[bool, str]:
    """Valida recursivamente argumentos contra AegisShield y anti-chaining sin falsos positivos en campos de código."""
    from aleph_core.security.aegis_shield import AegisShield

    _ = tool_name

    def _walk(value: Any, field_name: str, inside_code: bool) -> Tuple[bool, str]:
        is_code_field = inside_code or (field_name in STATIC_ANALYSIS_CODE_FIELDS)
        if isinstance(value, dict):
            for k, v in value.items():
                ok, msg = _walk(v, str(k), is_code_field)
                if not ok:
                    return False, msg
            return True, "OK"
        if isinstance(value, (list, tuple)):
            for item in value:
                ok, msg = _walk(item, field_name, is_code_field)
                if not ok:
                    return False, msg
            return True, "OK"
        if value is None:
            return True, "OK"
        text = str(value)
        report = AegisShield.scan_text(text)
        if not report.safe:
            return False, "AEGIS_BLOCKED:" + ",".join(f.rule_id for f in report.findings[:3])
        if not is_code_field and _SHELL_CHAIN_RE.search(text):
            return False, "AEGIS_BLOCKED:SHELL_CHAINING"
        return True, "OK"

    return _walk(arguments, "", False)


def _emit_audit_log(sub: str, client_id: str, tool_name: str, req_scope: str, args: Any, status: str, t0_ns: int) -> None:
    raw = json.dumps(args if args is not None else {}, sort_keys=True, ensure_ascii=False).encode("utf-8")
    _AUDIT_LOG.info(json.dumps({
        "timestamp": _dt.datetime.now(_dt.timezone.utc).isoformat(),
        "sub": str(sub or "anonymous"),
        "client_id": str(client_id or "unknown"),
        "tool_name": str(tool_name or ""),
        "required_scope": str(req_scope or ""),
        "args_sha256": hashlib.sha256(raw).hexdigest(),
        "status": status,
        "latency_ms": round((time.perf_counter_ns() - t0_ns) / 1_000_000.0, 2),
    }, ensure_ascii=False))


def create_remote_mcp_app(config: Optional[RemoteMCPConfig] = None, mcp_server: Any = None) -> Starlette:
    """Construye la app Starlette ASGI con OAuth 2.1 RS, executor acotado 512 MB-safe y AegisShield."""
    cfg = config if config is not None else RemoteMCPConfig.from_env()
    if cfg.auth_mode not in ("oauth2_jwt", "static_bearer"):
        raise ValueError(f"Unsupported ALEPH_MCP_AUTH_MODE: {cfg.auth_mode}")

    verifier = _JWKSVerifier(cfg)
    limiter = _SlidingWindowLimiter(cfg.rate_limit_rpm)
    server = mcp_server
    srv_lock = threading.Lock()
    exec_lock = threading.Lock()
    executor_holder: List[Optional[ThreadPoolExecutor]] = [None]
    cloud_memory_state: Dict[str, Any] = {
        "ready": False,
        "last_sync_epoch": 0.0,
        "refreshing": False,
    }
    cloud_lock = threading.Lock()

    def _get_executor() -> ThreadPoolExecutor:
        with exec_lock:
            if executor_holder[0] is None:
                executor_holder[0] = ThreadPoolExecutor(max_workers=cfg.max_workers, thread_name_prefix="aleph-mcp")
            return executor_holder[0]

    def _get_server() -> Any:
        nonlocal server
        with srv_lock:
            if server is None:
                from aleph_core.engine import AlephUniversalMCPServer
                server = AlephUniversalMCPServer()
            return server

    def _sync_cloud_memory_once(target_rt_dir: Optional[str] = None) -> None:
        if os.environ.get("ALEPH_DISABLE_AUTO_SYNC", "").strip() in ("1", "true", "TRUE"):
            return
        rt_dir = target_rt_dir
        with cloud_lock:
            if cloud_memory_state.get("refreshing"):
                return
            cloud_memory_state["refreshing"] = True
        try:
            from aleph_core.config import get_runtime_dir
            from aleph_core.evolution.meta_harness_h2 import GraduatedInstinctRegistry
            from aleph_core.memory.cloud_sync import BitemporalMemoryGraph, SupabaseCloudSyncClient

            if rt_dir is None:
                rt_dir = get_runtime_dir()
            if not rt_dir or not os.path.isdir(rt_dir):
                return
            client = SupabaseCloudSyncClient(timeout_sec=4.0)
            if not client.is_configured():
                return
            if not os.path.isdir(rt_dir):
                return
            client.sync_instincts(GraduatedInstinctRegistry(db_path=os.path.join(rt_dir, "instincts.db")))
            client.sync_temporal_facts(BitemporalMemoryGraph(db_path=os.path.join(rt_dir, "cloud_memory_cache.db")))
            cloud_memory_state["ready"] = True
            cloud_memory_state["last_sync_epoch"] = time.time()
        except Exception as exc:
            _AUDIT_LOG.debug("Cloud memory warmup/refresh skipped cleanly: %s", exc)
        finally:
            with cloud_lock:
                cloud_memory_state["refreshing"] = False

    def _warmup_runtime() -> Any:
        srv = _get_server()
        from aleph_core.security.aegis_shield import AegisShield
        from aleph_core.verification.z3_prover import Z3VerificationEngine

        _ = (AegisShield, Z3VerificationEngine)
        # Pre-calienta HippoRAG2 / Bitacora / FTS5 y sincroniza memoria cloud en Render (/tmp)
        try:
            srv.handle_jsonrpc_request(
                {"jsonrpc": "2.0", "id": 0, "method": "tools/call", "params": {"name": "aleph_bitacora_vault_status_and_telemetry", "arguments": {}}}
            )
        except Exception as exc:
            _AUDIT_LOG.debug("warmup telemetry skipped: %s", exc)
        _sync_cloud_memory_once()
        return srv

    def _exec_rpc(payload: Dict[str, Any]) -> Dict[str, Any]:
        return _get_server().handle_jsonrpc_request(payload)

    def _validate_and_exec_tool(tool_name: str, args: Dict[str, Any], rpc_payload: Dict[str, Any]) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
        safe_ok, reason = _validate_tool_arguments(tool_name, args)
        if not safe_ok:
            return False, reason, None
        return True, "OK", _get_server().handle_jsonrpc_request(rpc_payload)

    @asynccontextmanager
    async def lifespan(_app: Starlette):
        cloud_memory_state["lifespan_started"] = True
        ex = _get_executor()
        if server is None:
            await asyncio.get_running_loop().run_in_executor(ex, _warmup_runtime)
        try:
            yield
        finally:
            with exec_lock:
                cur_ex = executor_holder[0]
                executor_holder[0] = None
            if cur_ex is not None:
                cur_ex.shutdown(wait=False, cancel_futures=True)

    def _cors(origin: Optional[str]) -> Dict[str, str]:
        if origin and origin in cfg.allowed_origins:
            return {
                "Access-Control-Allow-Origin": origin,
                "Access-Control-Allow-Headers": "Authorization, Content-Type, Mcp-Session-Id",
                "Access-Control-Allow-Methods": "POST, OPTIONS",
                "Vary": "Origin",
            }
        return {"Vary": "Origin"}

    async def healthz(_req: Request) -> JSONResponse:
        cloud_ok = bool(
            (os.environ.get("ALEPH_SUPABASE_URL") or os.environ.get("SUPABASE_URL") or "").strip()
            and (
                os.environ.get("ALEPH_SUPABASE_KEY")
                or os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
                or ""
            ).strip()
        )
        return JSONResponse({
            "status": "ok",
            "cloud_sync_configured": cloud_ok,
            "cloud_memory_ready": bool(cloud_memory_state.get("ready", False)),
        })

    async def protected_resource_metadata(_req: Request) -> JSONResponse:
        return JSONResponse(
            {
                "resource": cfg.canonical_url,
                "authorization_servers": [cfg.oauth_issuer],
                "scopes_supported": list(SCOPES_SUPPORTED),
                "bearer_methods_supported": ["header"],
            },
            headers={"Cache-Control": "public, max-age=300"},
        )

    async def mcp_options(req: Request) -> Response:
        orig = req.headers.get("origin")
        return Response(status_code=403) if (orig and orig not in cfg.allowed_origins) else Response(status_code=204, headers=_cors(orig))

    async def handle_mcp_post(req: Request) -> Response:
        t0, origin = time.perf_counter_ns(), req.headers.get("origin")
        cors = _cors(origin)
        if origin and origin not in cfg.allowed_origins:
            return JSONResponse({"error": "origin_forbidden"}, status_code=403)
        if cfg.allowed_hosts and (req.headers.get("host") or "").split(":")[0].lower() not in cfg.allowed_hosts:
            return JSONResponse({"error": "host_forbidden"}, status_code=403)
        cl_raw = req.headers.get("content-length")
        if cl_raw is not None:
            try:
                if int(cl_raw) > cfg.max_body_bytes:
                    return JSONResponse({"error": "payload_too_large"}, status_code=413, headers=cors)
            except ValueError:
                return JSONResponse({"error": "invalid_content_length"}, status_code=400, headers=cors)

        auth_hdr = req.headers.get("authorization") or ""
        unauth_hdr = {**cors, "WWW-Authenticate": f'Bearer resource_metadata="{cfg.metadata_url()}"'}
        if not auth_hdr.startswith("Bearer ") or len(auth_hdr) <= 7:
            return JSONResponse({"error": "unauthorized"}, status_code=401, headers=unauth_hdr)
        token = auth_hdr[7:].strip()
        if cfg.auth_mode == "static_bearer":
            if not cfg.static_token or not hmac.compare_digest(token, cfg.static_token):
                return JSONResponse({"error": "invalid_token"}, status_code=401, headers=unauth_hdr)
            claims: Dict[str, Any] = {"sub": "static_local_operator", "client_id": "static_bearer", "scope": " ".join(SCOPES_SUPPORTED)}
        else:
            try:
                claims = verifier.verify(token)
            except Exception:
                return JSONResponse({"error": "invalid_token"}, status_code=401, headers=unauth_hdr)

        sub = str(claims.get("sub") or "unknown")
        client_id = str(claims.get("client_id") or claims.get("azp") or sub or "unknown")
        if not limiter.allow(f"{sub}:{req.client.host if req.client else 'unknown'}"):
            return JSONResponse({"error": "rate_limited"}, status_code=429, headers={**cors, "Retry-After": "60"})
        raw_body = await req.body()
        if len(raw_body) > cfg.max_body_bytes:
            return JSONResponse({"error": "payload_too_large"}, status_code=413, headers=cors)
        try:
            rpc = json.loads(raw_body.decode("utf-8"))
        except Exception:
            return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}, status_code=400, headers=cors)
        if not isinstance(rpc, dict):
            return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}, status_code=400, headers=cors)

        req_id, method = rpc.get("id"), str(rpc.get("method") or "")
        params = rpc.get("params") if isinstance(rpc.get("params"), dict) else {}
        if method == "notifications/initialized":
            return Response(status_code=202, headers=cors)

        loop = asyncio.get_running_loop()
        executor = _get_executor()

        cloud_env_ok = bool(
            (os.environ.get("ALEPH_SUPABASE_URL") or os.environ.get("SUPABASE_URL") or "").strip()
            and (os.environ.get("ALEPH_SUPABASE_KEY") or os.environ.get("SUPABASE_SERVICE_ROLE_KEY") or "").strip()
        )
        if (
            cloud_env_ok
            and cloud_memory_state.get("lifespan_started", False)
            and os.environ.get("ALEPH_DISABLE_AUTO_SYNC", "").strip() != "1"
            and (time.time() - float(cloud_memory_state.get("last_sync_epoch", 0.0))) >= 300.0
            and not cloud_memory_state.get("refreshing", False)
        ):
            from aleph_core.config import get_runtime_dir

            req_rt_dir = get_runtime_dir()
            with cloud_lock:
                cloud_memory_state["last_sync_epoch"] = time.time()
            executor.submit(_sync_cloud_memory_once, req_rt_dir)

        if method == "tools/list":
            full_sov = await asyncio.wait_for(
                loop.run_in_executor(executor, _exec_rpc, {"jsonrpc": "2.0", "id": req_id, "method": "tools/list", "params": {"profile": "sovereign"}}),
                timeout=cfg.tool_timeout_sec,
            )
            safe_tools = [t for t in full_sov.get("result", {}).get("tools", []) if t.get("name") in REMOTE_SOVEREIGN_SCOPES]
            _emit_audit_log(sub, client_id, "tools/list", "none", {"profile": "remote_sovereign"}, "OK", t0)
            return JSONResponse({"jsonrpc": "2.0", "id": req_id, "result": {"tools": safe_tools}}, headers=cors)

        if method == "tools/call":
            tool_name = str(params.get("name") or "")
            args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
            if tool_name not in REMOTE_SOVEREIGN_SCOPES:
                _emit_audit_log(sub, client_id, tool_name, "forbidden", args, "TOOL_FORBIDDEN", t0)
                return JSONResponse({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32003, "message": f"Tool blocked in remote_sovereign profile: {tool_name}"}}, status_code=403, headers=cors)
            req_scope = REMOTE_SOVEREIGN_SCOPES[tool_name]
            if req_scope not in _extract_scopes(claims):
                _emit_audit_log(sub, client_id, tool_name, req_scope, args, "INSUFFICIENT_SCOPE", t0)
                return JSONResponse(
                    {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32001, "message": f"Missing required scope: {req_scope}"}},
                    status_code=403,
                    headers={**cors, "WWW-Authenticate": f'Bearer error="insufficient_scope", scope="{req_scope}"'},
                )
            rpc_payload = {"jsonrpc": "2.0", "id": req_id, "method": "tools/call", "params": {"name": tool_name, "arguments": args}}
            try:
                safe_ok, reason, res = await asyncio.wait_for(
                    loop.run_in_executor(executor, _validate_and_exec_tool, tool_name, args, rpc_payload),
                    timeout=cfg.tool_timeout_sec,
                )
            except asyncio.TimeoutError:
                _emit_audit_log(sub, client_id, tool_name, req_scope, args, "timeout", t0)
                return JSONResponse({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32000, "message": "Tool execution timed out"}}, status_code=504, headers=cors)
            if not safe_ok:
                _emit_audit_log(sub, client_id, tool_name, req_scope, args, reason, t0)
                return JSONResponse({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32002, "message": reason}}, status_code=403, headers=cors)
            _emit_audit_log(sub, client_id, tool_name, req_scope, args, "OK", t0)
            return JSONResponse(res, headers=cors)

        res = await asyncio.wait_for(
            loop.run_in_executor(executor, _exec_rpc, rpc),
            timeout=cfg.tool_timeout_sec,
        )
        _emit_audit_log(sub, client_id, method, "none", {}, "OK", t0)
        return JSONResponse(res, headers=cors)

    return Starlette(
        lifespan=lifespan,
        routes=[
            Route("/healthz", healthz, methods=["GET"]),
            Route("/.well-known/oauth-protected-resource", protected_resource_metadata, methods=["GET"]),
            Route("/.well-known/oauth-protected-resource/mcp", protected_resource_metadata, methods=["GET"]),
            Route("/mcp", mcp_options, methods=["OPTIONS"]),
            Route("/mcp", handle_mcp_post, methods=["POST"]),
        ],
    )


def run_remote_mcp_server(host: str = "0.0.0.0", port: int = 8080) -> int:
    import uvicorn

    cfg = RemoteMCPConfig.from_env()
    app = create_remote_mcp_app(cfg)
    uvicorn.run(app, host=host, port=int(port), log_level="info", access_log=False)
    return 0
