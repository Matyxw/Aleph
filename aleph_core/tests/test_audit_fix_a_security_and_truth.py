# -*- coding: utf-8 -*-
"""Suite adversarial real de Auditoria Forense Prompt Quirurgico A (Zero Mocks de Seguridad)."""
from __future__ import annotations

import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import threading
import time
from typing import Any, Tuple

import httpx
import pytest

from aleph_cli import _build_sovereign_skill_md
from aleph_core.engine import AlephUniversalMCPServer
from aleph_core.memory.llm_wiki import CompiledLLMWiki
from aleph_core.omniscient.research_security import OmniscientCampaignRunner
from aleph_core.remote.jarvis_cockpit_api import (
    HumanApprovalGate,
    _validate_video_studio_path,
    create_cockpit_app,
)
from aleph_core.router.executive_preflight import ExecutivePreflight
from aleph_core.verification.semantic_patch import SemanticPatchEngine, SemanticPatchResult
from aleph_core.verification.z3_prover import (
    SemanticPatchEngine as Z3SemanticPatchEngine,
    SemanticPatchResult as Z3SemanticPatchResult,
)

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
PHANTOM_DELETED_TOOLS = (
    "aleph_design_create",
    "aleph_design_compile",
    "aleph_design_audit",
    "aleph_audit_and_repair_design_tokens_wcag",
    "aleph_build_pagerank_repomap",
    "aleph_verify_zero_downtime_ddl",
)


def _static_dir(base_dir: str) -> str:
    sdir = os.path.join(base_dir, "cockpit_static")
    os.makedirs(sdir, exist_ok=True)
    Path(os.path.join(sdir, "index.html")).write_text(
        "<!doctype html><html><head><title>Cockpit</title></head><body><div id='root'>OK</div></body></html>\n",
        encoding="utf-8",
    )
    return sdir


def _doc_server() -> Tuple[ThreadingHTTPServer, threading.Thread, int]:
    class _H(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            body = b"<html><head><title>Aleph Audit Doc</title></head><body><h1>Bitemporal Audit</h1><p>CompiledLLMWiki test.</p></body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return None

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _H)
    thr = threading.Thread(target=srv.serve_forever, daemon=True)
    thr.start()
    return srv, thr, int(srv.server_address[1])


def test_1_cockpit_anti_remove_human_bypass_blocked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """P0-1A: Bloquea robo de /api/session-token sin Sec-Fetch-Site=same-origin y exige token humano separado."""
    monkeypatch.delenv("ALEPH_HUMAN_APPROVAL_PIN", raising=False)
    sdir = _static_dir(str(tmp_path))
    sess_tok, app_tok = "sess-audit-a-01", "human-app-secret-a-02"
    app = create_cockpit_app(repo_root=REPO_ROOT, static_dir=sdir, session_token=sess_tok, approval_token=app_tok)

    async def _run() -> None:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8780") as cl:
            assert (await cl.get("/api/session-token")).status_code == 403
            assert "cockpit_token" not in (await cl.get("/api/session-token")).text
            assert (await cl.get("/api/session-token", headers={"Sec-Fetch-Site": "cross-site"})).status_code == 403

            r_same = await cl.get("/api/session-token", headers={"Sec-Fetch-Site": "same-origin", "Origin": "http://127.0.0.1:8780"})
            assert r_same.status_code == 200
            assert r_same.json().get("cockpit_token") == sess_tok
            assert app_tok not in r_same.text and "human_approval_token" not in r_same.json()

            r_fetch = await cl.get("/", headers={"Sec-Fetch-Dest": "empty"})
            assert r_fetch.status_code == 200 and "aleph-cockpit-token" in r_fetch.text
            assert "aleph-human-approval-token" not in r_fetch.text

            r_nav = await cl.get("/", headers={"Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"})
            assert r_nav.status_code == 200
            assert r_nav.headers.get("cache-control") == "no-store"
            assert r_nav.headers.get("x-frame-options") == "DENY"
            assert r_nav.headers.get("x-content-type-options") == "nosniff"
            m = re.search(r'<meta name="aleph-human-approval-token" content="([^"]+)"', r_nav.text)
            assert m is not None and m.group(1) == app_tok

            hdrs = {"X-Aleph-Cockpit-Token": sess_tok, "Origin": "http://127.0.0.1:8780"}
            r_req = await cl.post("/api/approvals/request", headers=hdrs, json={"worker_id": "w1", "action_type": "write_file", "target": os.path.join(str(tmp_path), "ext", "index.html"), "summary": "Write"})
            assert r_req.status_code == 200
            aid = r_req.json()["approval_id"]

            assert (await cl.post(f"/api/approvals/{aid}/decide", headers=hdrs, json={"decision": "approve", "actor_role": "human"})).status_code == 403
            assert (await cl.post(f"/api/approvals/{aid}/decide", headers={**hdrs, "X-Aleph-Human-Approval": "forged"}, json={"decision": "approve", "actor_role": "human"})).status_code == 403

            r_ok = await cl.post(f"/api/approvals/{aid}/decide", headers={**hdrs, "X-Aleph-Human-Approval": app_tok}, json={"decision": "approve", "actor_role": "human", "actor_id": "owner-ui"})
            assert r_ok.status_code == 200 and r_ok.json()["status"] == "approved"

    asyncio.run(_run())


def test_2_cockpit_video_render_allowlist_and_traversal_blocked(tmp_path: Path) -> None:
    """P0-1B: POST /api/video/render bloquea traversal, rutas fuera de allowlist y repo_root."""
    sdir = _static_dir(str(tmp_path))
    allowed = os.path.join(str(tmp_path), "allowed_video")
    outside = os.path.join(str(tmp_path), "outside_secret")
    os.makedirs(allowed, exist_ok=True)
    os.makedirs(outside, exist_ok=True)

    assert os.path.abspath(allowed) in _validate_video_studio_path(os.path.join(allowed, "p1"), [allowed], REPO_ROOT)
    with pytest.raises((PermissionError, ValueError)):
        _validate_video_studio_path(os.path.join(allowed, "..", "outside_secret"), [allowed], REPO_ROOT)
    with pytest.raises((PermissionError, ValueError)):
        _validate_video_studio_path(os.path.join(REPO_ROOT, "evil_out"), [allowed, REPO_ROOT], REPO_ROOT)

    app = create_cockpit_app(repo_root=REPO_ROOT, static_dir=sdir, session_token="sess-vid-03", allowed_video_roots=[allowed])

    async def _run() -> None:
        hdrs = {"X-Aleph-Cockpit-Token": "sess-vid-03", "Origin": "http://127.0.0.1:8780"}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8780") as cl:
            assert (await cl.post("/api/video/render", headers=hdrs, json={"project_dir": outside, "output_mp4": os.path.join(outside, "p.mp4")})).status_code == 403
            assert (await cl.post("/api/video/render", headers=hdrs, json={"project_dir": allowed + "/../outside_secret", "output_mp4": os.path.join(allowed, "ok.mp4")})).status_code == 403
            assert (await cl.post("/api/video/render", headers=hdrs, json={"project_dir": os.path.join(REPO_ROOT, "evil"), "output_mp4": os.path.join(REPO_ROOT, "evil", "o.mp4")})).status_code == 403

    asyncio.run(_run())


def test_3_human_approval_gate_allows_external_project_blocks_layer0_and_git(tmp_path: Path) -> None:
    """P0-1C: Permite rutas de proyectos externos (incluso con '/') pero bloquea Capa 0, .git y OS criticas."""
    gate = HumanApprovalGate()
    ext_posix = os.path.join(str(tmp_path), "Desktop", "mi_proj", "index.html").replace("\\", "/")
    ticket = gate.request_approval("fe-agent", "write_file", ext_posix, "Landing", REPO_ROOT)
    assert ticket["status"] == "pending" and "approval_id" in ticket

    for bad in (
        os.path.join(REPO_ROOT, ".git", "config"),
        os.path.join(REPO_ROOT, "aleph_core", "security", "immutable_boundary.py"),
        os.path.join(REPO_ROOT, ".aleph", "hooks", "pre_tool_use.py"),
        "C:/Windows/System32/drivers/etc/hosts",
    ):
        with pytest.raises((PermissionError, ValueError)):
            gate.request_approval("rogue", "write_file", bad, "Escape", REPO_ROOT)


def test_4_cockpit_lifespan_shuts_down_executor_without_thread_leak(tmp_path: Path) -> None:
    """P0-1D: _lifespan cierra ThreadPoolExecutor limpiamente al apagar y evita fugas de hilos."""
    sdir = _static_dir(str(tmp_path))

    async def _run() -> None:
        for i in range(3):
            app = create_cockpit_app(repo_root=REPO_ROOT, static_dir=sdir, session_token=f"tok-{i}")
            async with app.router.lifespan_context(app):
                assert app.state.executor is not None
                assert app.state.executor.submit(lambda x: x + 1, 41).result(timeout=5.0) == 42
                assert app.state.executor_shutdown is False
            assert app.state.executor_shutdown is True and getattr(app.state.executor, "_shutdown", False) is True

    base_n = sum(1 for t in threading.enumerate() if t.name.startswith("aleph-cockpit"))
    asyncio.run(_run())
    time.sleep(0.05)
    after_n = sum(1 for t in threading.enumerate() if t.name.startswith("aleph-cockpit") and t.is_alive())
    assert after_n <= base_n


def test_5_omniscient_ingest_urls_to_pack_sync_wiki_real(tmp_path: Path) -> None:
    """P0-2: OmniscientCampaignRunner.ingest_urls_to_pack(..., sync_wiki=True) funciona end-to-end sin TypeError."""
    srv, thr, port = _doc_server()
    try:
        packs_dir = os.path.join(str(tmp_path), "packs")
        runner = OmniscientCampaignRunner(repo_root=REPO_ROOT, packs_root=packs_dir)
        res = runner.ingest_urls_to_pack("bitemporal_audit", [f"http://127.0.0.1:{port}/doc.html"], allow_local_for_test=True, sync_wiki=True)
        assert res["wiki_synced"] is True
        wiki_dir = os.path.join(res["pack_dir"], "wiki")
        assert os.path.isfile(os.path.join(wiki_dir, "wiki", "index.md"))
        lint = CompiledLLMWiki(wiki_dir).lint_vault()
        assert lint["raw_integrity_errors"] == [] and lint["total_pages"] >= 1
    finally:
        srv.shutdown()
        srv.server_close()
        thr.join(timeout=2.0)


def test_6_no_phantom_tools_in_skill_md_or_executive_preflight() -> None:
    """P0-3: Ni SKILL.md ni ExecutivePreflight ni jarvis_cockpit_api refieren las 6 herramientas borradas."""
    live_tools = {str(t.get("name") or "") for t in AlephUniversalMCPServer().get_tools_manifest()}
    assert len(live_tools) == 21
    skill_md = _build_sovereign_skill_md()
    preflight = ExecutivePreflight.analyze("diseñar landing UI React nivel Awwwards", repo_root=REPO_ROOT)
    pf_blob = json.dumps(preflight, ensure_ascii=False)
    ep_src = Path(os.path.join(REPO_ROOT, "aleph_core", "router", "executive_preflight.py")).read_text(encoding="utf-8")
    ck_src = Path(os.path.join(REPO_ROOT, "aleph_core", "remote", "jarvis_cockpit_api.py")).read_text(encoding="utf-8")

    for ph in PHANTOM_DELETED_TOOLS:
        assert ph not in skill_md and ph not in pf_blob and ph not in ep_src and ph not in ck_src
    for jt in (preflight.get("jit_tools") or []):
        assert str(jt) in live_tools


def test_7_semantic_patch_dedup_dead_client_gone_and_cert_truth() -> None:
    """P2: semantic_patch reexporta z3_prover, aleph_mcp_client.py eliminado, y .aleph-cert.json sin cifras fosiles."""
    assert SemanticPatchEngine is Z3SemanticPatchEngine and SemanticPatchResult is Z3SemanticPatchResult
    assert not os.path.exists(os.path.join(REPO_ROOT, "aleph_mcp_client.py"))

    live_n = len(AlephUniversalMCPServer().get_tools_manifest())
    cert = json.loads(Path(os.path.join(REPO_ROOT, ".aleph-cert.json")).read_text(encoding="utf-8"))
    for k in ("formal_engines_total", "mcp_tools_verified", "design_mcp_tools_verified"):
        assert k not in cert
    assert int(cert.get("mcp_tools_total", -1)) == live_n and int(cert.get("skipped_tests_total", -1)) == 0
    assert int(cert.get("pytest_tests_total", 0)) >= 225

    gov = json.loads(Path(os.path.join(REPO_ROOT, ".aleph", "UNIFIED_GOVERNANCE_MANIFEST.json")).read_text(encoding="utf-8"))
    assert int(gov.get("mcp_tools_count", -1)) == live_n and int(gov.get("skipped_tests_count", -1)) == 0
