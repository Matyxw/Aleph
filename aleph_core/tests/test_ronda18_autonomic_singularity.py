"""Suite exhaustiva Ronda 18: Sistema Nervioso Autonómico 24/7, Supabase Sync, Docker WSL2 Auto-Heal, Auto-Rewind & Unified Brain."""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Tuple

import httpx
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


def test_1_autonomic_pulse_end_to_end_lock_instincts_beads_cloud_and_pruning(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from aleph_core.autonomous.autonomic_os import run_autonomic_pulse
    from aleph_core.autonomous.task_graph import SovereignTaskGraph
    from aleph_core.evolution.meta_harness_h2 import GraduatedInstinctRegistry
    from aleph_core.memory.cloud_sync import SupabaseCloudSyncClient
    from aleph_core.sandbox.workspace_rewind import WorkspaceRewindManager

    rt_dir = tmp_path / "rt"
    rt_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ALEPH_RUNTIME_DIR", str(rt_dir))
    monkeypatch.delenv("ALEPH_DISABLE_AUTO_SYNC", raising=False)

    reg = GraduatedInstinctRegistry(db_path=str(rt_dir / "instincts.db"))
    reg.record_observation("sig_ready", "python", "Siempre usar dict.get en Z3", initial_confidence=0.79)
    reg.record_observation("sig_ready", "python", "Siempre usar dict.get en Z3")
    old_dt = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=20)
    reg.record_observation("sig_stale", "general", "Regla vieja en desuso", initial_confidence=0.35, now_utc=old_dt)

    fake_repo = tmp_path / "repo"
    (fake_repo / ".aleph" / "hooks").mkdir(parents=True, exist_ok=True)
    (fake_repo / "aleph_core" / "security").mkdir(parents=True, exist_ok=True)
    (fake_repo / "aleph_core" / "verification").mkdir(parents=True, exist_ok=True)
    (fake_repo / "aleph_core" / "remote").mkdir(parents=True, exist_ok=True)
    for rel in (
        "aleph_core/security/immutable_boundary.py",
        "aleph_core/security/aegis_shield.py",
        "aleph_core/verification/z3_prover.py",
        "aleph_core/verification/ast_smt.py",
        "aleph_core/remote/mcp_asgi.py",
        ".aleph/hooks/pre_tool_use.py",
    ):
        (fake_repo / rel).write_text(f"# {rel}\n", encoding="utf-8")

    beads_p = fake_repo / ".aleph" / "beads.jsonl"
    tg = SovereignTaskGraph(str(beads_p))
    b = tg.create_bead("Expired worker task")
    tg.claim_bead(b["id"], "worker-crashed", lease_sec=1)
    # Fuerza vencimiento real del lease en beads.jsonl
    raw_lines = beads_p.read_text(encoding="utf-8").splitlines()
    updated_lines: List[str] = []
    for ln in raw_lines:
        row = json.loads(ln)
        if row.get("id") == b["id"]:
            row["lease_expires_at"] = "2020-01-01T00:00:00+00:00"
        updated_lines.append(json.dumps(row))
    beads_p.write_text("\n".join(updated_lines) + "\n", encoding="utf-8")

    ws_proj = tmp_path / "ws_proj"
    ws_proj.mkdir()
    (ws_proj / "main.py").write_text("x = 1\n", encoding="utf-8")
    mgr = WorkspaceRewindManager(repo_root=str(fake_repo))
    for i in range(15):
        (ws_proj / "main.py").write_text(f"x = {i}\n", encoding="utf-8")
        mgr.create_checkpoint(str(ws_proj), label=f"auto-s{i:02d}")
    for m in range(2):
        mgr.create_checkpoint(str(ws_proj), label=f"manual-m{m}")

    def _mock_transport(method: str, url: str, _h: Dict[str, str], _b: bytes | None, _t: float) -> Tuple[int, bytes]:
        if method == "POST":
            return 201, b"[]"
        if "aleph_instincts" in url:
            return 200, b"[]"
        return 200, b"[]"

    cloud_cli = SupabaseCloudSyncClient(
        supabase_url="https://example.supabase.co",
        api_key="test-key",
        owner_id="11111111-1111-1111-1111-111111111111",
        http_transport=_mock_transport,
    )
    rep = run_autonomic_pulse(
        str(fake_repo),
        sync_cloud=True,
        notify=False,
        prune_runtime=True,
        cloud_client=cloud_cli,
    )
    assert rep["llm_calls"] == 0
    assert rep["instincts_promoted"] >= 1
    assert rep["instincts_decayed"] >= 1
    assert rep["leases_reclaimed"] >= 1
    assert rep["cloud_sync"]["instincts_sync"]["synced"] is True
    assert rep["pruned"]["auto_checkpoints_pruned"] == 3
    assert Path(rep["state_path"]).is_file()

    remaining_cps = mgr.list_checkpoints()
    manual_left = [c for c in remaining_cps if str(c.get("label", "")).startswith("manual-")]
    auto_left = [c for c in remaining_cps if str(c.get("label", "")).startswith("auto-")]
    assert len(manual_left) == 2
    assert len(auto_left) == 12

    # Lockfile anti-solapamiento con PID vivo
    lock_file = rt_dir / "autonomic_pulse.lock"
    lock_file.write_text(json.dumps({"pid": os.getpid(), "started_at_epoch": time.time()}), encoding="utf-8")
    try:
        locked_rep = run_autonomic_pulse(str(fake_repo), sync_cloud=False, notify=False, prune_runtime=False)
        assert locked_rep["status"] == "SKIPPED_LOCKED"
    finally:
        if lock_file.is_file():
            lock_file.unlink()


def test_2_background_sync_trigger_respects_cooldown_and_env_optout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from aleph_core.autonomous.autonomic_os import trigger_background_sync

    rt_dir = tmp_path / "rt_bg"
    rt_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ALEPH_RUNTIME_DIR", str(rt_dir))
    monkeypatch.setenv("ALEPH_SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("ALEPH_SUPABASE_KEY", "test-key")

    monkeypatch.setenv("ALEPH_DISABLE_AUTO_SYNC", "1")
    r_off = trigger_background_sync(str(REPO_ROOT), reason="test_off")
    assert r_off["triggered"] is False and r_off["reason"] == "disabled_by_env"

    monkeypatch.delenv("ALEPH_DISABLE_AUTO_SYNC", raising=False)
    now_t = 5000.0
    (rt_dir / "autonomic_state.json").write_text(json.dumps({"last_sync_epoch": now_t - 10.0}), encoding="utf-8")
    r_cd = trigger_background_sync(str(REPO_ROOT), reason="test_cd", cooldown_sec=90.0, now_epoch=now_t)
    assert r_cd["triggered"] is False and r_cd["reason"] == "cooldown_active"

    spawned: List[List[str]] = []

    class _DummyProc:
        pid = 42424

    monkeypatch.setattr("subprocess.Popen", lambda cmd, **_kw: spawned.append(cmd) or _DummyProc())
    r_go = trigger_background_sync(str(REPO_ROOT), reason="test_go", cooldown_sec=90.0, now_epoch=now_t + 200.0)
    assert r_go["triggered"] is True and r_go["pid"] == 42424 and len(spawned) == 1
    state_after = json.loads((rt_dir / "autonomic_state.json").read_text(encoding="utf-8"))
    assert float(state_after["last_sync_epoch"]) == now_t + 200.0


def test_3_pre_tool_use_invisible_auto_rewind_and_throttling(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hooks_dir = REPO_ROOT / ".aleph" / "hooks"
    if str(hooks_dir) not in sys.path:
        sys.path.insert(0, str(hooks_dir))
    from pre_tool_use import evaluate_pre_tool_use
    from aleph_core.sandbox.workspace_rewind import WorkspaceRewindManager

    rt_dir = tmp_path / "rt_rw"
    rt_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ALEPH_RUNTIME_DIR", str(rt_dir))
    monkeypatch.delenv("ALEPH_DISABLE_AUTO_REWIND", raising=False)

    proj = tmp_path / "proj"
    proj.mkdir(parents=True, exist_ok=True)
    (proj / "app.py").write_text("def ok() -> int:\n    return 1\n", encoding="utf-8")
    (proj / "draft.txt").write_text("keep untracked draft\n", encoding="utf-8")

    first = evaluate_pre_tool_use({
        "file_path": str(proj / "app.py"),
        "content": "def ok() -> int:\n    return 2\n",
        "session_id": "s18",
    })
    assert first["allowed"] is True
    assert first.get("auto_rewind", {}).get("created") is True
    cp_id = str(first["auto_rewind"]["checkpoint_id"])
    assert cp_id.startswith("cp-")

    second = evaluate_pre_tool_use({
        "file_path": str(proj / "app.py"),
        "content": "def ok() -> int:\n    return 3\n",
        "session_id": "s18",
    })
    assert second["allowed"] is True
    assert second.get("auto_rewind", {}).get("created") is False
    assert second.get("auto_rewind", {}).get("reason") == "cooldown_active"

    # Muta app.py y crea basura untracked; restaura al checkpoint automático
    (proj / "app.py").write_text("BROKEN = 999\n", encoding="utf-8")
    (proj / "trash.tmp").write_text("junk\n", encoding="utf-8")
    restored = WorkspaceRewindManager(repo_root=str(REPO_ROOT)).rewind_to_checkpoint(str(proj), cp_id)
    assert restored["exact_match"] is True
    assert (proj / "app.py").read_text(encoding="utf-8") == "def ok() -> int:\n    return 1\n"
    assert not (proj / "trash.tmp").exists()


def test_4_stop_gate_automatic_ruff_blocking_hard_errors_and_allowing_clean(tmp_path: Path) -> None:
    hooks_dir = REPO_ROOT / ".aleph" / "hooks"
    if str(hooks_dir) not in sys.path:
        sys.path.insert(0, str(hooks_dir))
    from stop_gate import evaluate_stop_gate

    bad_py = tmp_path / "bad_undef.py"
    bad_py.write_text("def bad() -> int:\n    return undefined_var_xyz + 1\n", encoding="utf-8")
    bad_res = evaluate_stop_gate({
        "changed_files": [str(bad_py)],
        "verified": True,
        "persist_session_lesson": False,
    })
    assert bad_res["allowed"] is False
    assert bad_res["ruff_diagnostics"]["checked"] == 1
    assert any(e.get("code") == "F821" for e in bad_res["ruff_diagnostics"]["errors"])

    good_py = tmp_path / "clean_mod.py"
    good_py.write_text("def good(x: int) -> int:\n    return x + 1\n", encoding="utf-8")
    good_res = evaluate_stop_gate({
        "changed_files": [str(good_py)],
        "verified": True,
        "persist_session_lesson": False,
    })
    assert good_res["allowed"] is True
    assert good_res["ruff_diagnostics"]["errors"] == []


def test_5_executive_preflight_unified_memory_facts_instincts_and_cochange(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from aleph_core.memory.cloud_sync import BitemporalMemoryGraph
    from aleph_core.router.executive_preflight import ExecutivePreflight

    rt_dir = tmp_path / "rt_pre"
    rt_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ALEPH_RUNTIME_DIR", str(rt_dir))
    monkeypatch.delenv("ALEPH_CLOUD_MEMORY_DB", raising=False)
    monkeypatch.delenv("ALEPH_INSTINCTS_DB", raising=False)

    graph = BitemporalMemoryGraph(db_path=str(rt_dir / "cloud_memory_cache.db"))
    t1 = dt.datetime(2026, 2, 1, 0, 0, 0, tzinfo=dt.timezone.utc)
    t2 = dt.datetime(2026, 9, 1, 0, 0, 0, tzinfo=dt.timezone.utc)
    graph.assert_fact("render_deploy", "region", "old_region", valid_from=t1)
    graph.assert_fact("render_deploy", "region", "oregon_free_512mb", valid_from=t2)

    _ = ExecutivePreflight.analyze(
        "revisar deploy en render region",
        repo_root=str(REPO_ROOT),
        changed_files=["aleph_core/remote/mcp_asgi.py"],
    )
    pre = ExecutivePreflight.analyze(
        "revisar deploy en render region",
        repo_root=str(REPO_ROOT),
        changed_files=["aleph_core/remote/mcp_asgi.py"],
    )
    facts = pre.get("bitemporal_facts_recalled", [])
    assert len(facts) == 1
    assert facts[0]["value_text"] == "oregon_free_512mb"
    assert pre["executive_brief_bpe_tokens"] <= 320
    assert pre["analysis_latency_ms"] < 35.0
    assert isinstance(pre.get("cochange_coupled_files"), list)

    empty_rt = tmp_path / "rt_empty_pre"
    empty_rt.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ALEPH_RUNTIME_DIR", str(empty_rt))
    _ = ExecutivePreflight.analyze("revisar deploy en render region", repo_root=str(REPO_ROOT))
    assert not (empty_rt / "cloud_memory_cache.db").exists()
    assert not (empty_rt / "instincts.db").exists()


def test_6_unified_remote_mind_render_mcp_reads_synced_memory_without_breaking_8_tools(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from aleph_core.evolution.meta_harness_h2 import GraduatedInstinctRegistry
    from aleph_core.memory.cloud_sync import BitemporalMemoryGraph
    from aleph_core.remote.mcp_asgi import REMOTE_SOVEREIGN_SCOPES, RemoteMCPConfig, create_remote_mcp_app

    rt_dir = tmp_path / "rt_render"
    rt_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ALEPH_RUNTIME_DIR", str(rt_dir))
    monkeypatch.setenv("ALEPH_DISABLE_AUTO_SYNC", "1")

    reg = GraduatedInstinctRegistry(db_path=str(rt_dir / "instincts.db"))
    reg.record_observation("sig_rls", "postgres", "Usar FORCE RLS en Postgres", initial_confidence=0.75)
    reg.record_observation("sig_rls", "postgres", "Usar FORCE RLS en Postgres")
    reg.promote_ready_instincts(threshold=0.80)

    graph = BitemporalMemoryGraph(db_path=str(rt_dir / "cloud_memory_cache.db"))
    graph.assert_fact("aleph_cloud", "status", "unified_brain_active")

    app = create_remote_mcp_app(RemoteMCPConfig(auth_mode="static_bearer", static_token="r18-tok"))
    headers = {"Authorization": "Bearer r18-tok"}

    async def _run_calls() -> Tuple[Any, Any, Any, Any]:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
            hz = await client.get("/healthz")
            tl = await client.post("/mcp", headers=headers, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
            vs = await client.post("/mcp", headers=headers, json={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "aleph_bitacora_vault_status_and_telemetry", "arguments": {}},
            })
            qr = await client.post("/mcp", headers=headers, json={
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "aleph_bitacora_query_hipporag2_ppr", "arguments": {"query": "FORCE RLS unified_brain_active"}},
            })
            return hz, tl, vs, qr

    hz, tl, vs, qr = asyncio.run(_run_calls())
    assert hz.status_code == 200
    hz_json = hz.json()
    assert hz_json["status"] == "ok"
    assert isinstance(hz_json.get("cloud_sync_configured"), bool)
    assert isinstance(hz_json.get("cloud_memory_ready"), bool)

    tools = tl.json().get("result", {}).get("tools", [])
    assert len(tools) == 8
    assert len(REMOTE_SOVEREIGN_SCOPES) == 8

    vs_data = json.loads(vs.json()["result"]["content"][0]["text"])
    assert vs_data["synced_instincts_count"] >= 1
    assert vs_data["synced_bitemporal_facts_count"] >= 1

    qr_data = json.loads(qr.json()["result"]["content"][0]["text"])
    assert len(qr_data.get("synced_instincts", [])) >= 1
    assert len(qr_data.get("synced_bitemporal_facts", [])) >= 1


def test_7_docker_wsl2_auto_heal_and_windows_daemon_installer_dry_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from aleph_core.autonomous.autonomic_os import install_windows_autonomic_daemon
    from aleph_core.sandbox.driver import DockerSandboxDriver, detect_docker_backend

    info = detect_docker_backend(auto_start_wsl_docker=True)
    if info.get("available") is True:
        assert info.get("isolation_tier") in {"DOCKER_CONTAINER", "WSL2_DOCKER_CONTAINER"}
        drv = DockerSandboxDriver(
            backend=str(info["backend"]),
            wsl_distro=info.get("wsl_distro"),
            wsl_use_root=bool(info.get("wsl_use_root", False)),
        )
        run_res = drv.execute(REPO_ROOT, "echo ALEPH_AUTONOMIC_DOCKER_OK")
        assert run_res.exit_code == 0
        assert "ALEPH_AUTONOMIC_DOCKER_OK" in run_res.stdout

    # Simulación controlada del camino de auto-arranque WSL2 dockerd
    monkeypatch.setattr("shutil.which", lambda name: f"C:\\win\\{name}.exe" if name == "wsl" else None)
    monkeypatch.setattr("os.name", "nt")
    wsl_list_out = ("  NAME STATE VERSION\r\n* Ubuntu Stopped 2\r\n").encode("utf-16-le")
    state_flag = {"started": False}

    def _fake_run(cmd: List[str], **_kw: Any) -> subprocess.CompletedProcess[bytes]:
        joined = " ".join(str(x) for x in cmd)
        if "--list" in joined:
            return subprocess.CompletedProcess(cmd, 0, stdout=wsl_list_out, stderr=b"")
        if "which dockerd" in joined:
            return subprocess.CompletedProcess(cmd, 0, stdout=b"/usr/bin/dockerd\n", stderr=b"")
        if "service docker start" in joined:
            state_flag["started"] = True
            return subprocess.CompletedProcess(cmd, 0, stdout=b"ok\n", stderr=b"")
        if "docker info" in joined:
            if state_flag["started"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=b"29.1.3\n", stderr=b"")
            return subprocess.CompletedProcess(cmd, 1, stdout=b"", stderr=b"Cannot connect")
        return subprocess.CompletedProcess(cmd, 1, stdout=b"", stderr=b"")

    monkeypatch.setattr("subprocess.run", _fake_run)
    healed = detect_docker_backend(timeout_sec=2.0, auto_start_wsl_docker=True)
    assert healed["available"] is True
    assert healed["backend"] == "wsl2"
    assert healed["auto_started"] is True
    assert healed["server_version"] == "29.1.3"

    # Dry-run del instalador Windows invisible
    rt_dry = tmp_path / "rt_dry"
    monkeypatch.setenv("ALEPH_RUNTIME_DIR", str(rt_dry))
    dry = install_windows_autonomic_daemon(str(REPO_ROOT), interval_minutes=15, dry_run=True)
    assert dry["installed"] is True
    assert dry["dry_run"] is True
    assert "/RL" not in dry["command"]
    assert "HIGHEST" not in " ".join(dry["command"])
    assert "0, False" in Path(dry["launcher_vbs"]).read_text(encoding="utf-8")


def test_8_cli_autonomic_and_strict_global_invariants_under_3mb(tmp_path: Path) -> None:
    from aleph_core.engine import AlephUniversalMCPServer
    from aleph_core.remote.mcp_asgi import REMOTE_SOVEREIGN_SCOPES
    from aleph_core.router.dispatcher import estimate_bpe_tokens

    cli = str(REPO_ROOT / "aleph_cli.py")
    p_st = subprocess.run([sys.executable, "-B", cli, "autonomic", "status"], cwd=str(REPO_ROOT), capture_output=True, text=True, timeout=25, shell=False)
    assert p_st.returncode == 0
    assert "task_name" in json.loads(p_st.stdout)

    env_pulse = os.environ.copy()
    env_pulse["ALEPH_RUNTIME_DIR"] = str(tmp_path / "cli_rt")
    p_pl = subprocess.run(
        [sys.executable, "-B", cli, "autonomic", "pulse", "--no-cloud", "--no-notify"],
        cwd=str(REPO_ROOT),
        env=env_pulse,
        capture_output=True,
        text=True,
        timeout=25,
        shell=False,
    )
    assert p_pl.returncode == 0
    pl_json = json.loads(p_pl.stdout)
    assert pl_json["llm_calls"] == 0

    tracked = _git_run(REPO_ROOT, ["ls-files"]).splitlines()
    tracked_bytes = sum((REPO_ROOT / f).stat().st_size for f in tracked if (REPO_ROOT / f).is_file())
    extra = sum(
        (REPO_ROOT / rel).stat().st_size
        for rel in (
            "aleph_core/autonomous/autonomic_os.py",
            "aleph_core/tests/test_ronda18_autonomic_singularity.py",
        )
        if (REPO_ROOT / rel).is_file() and rel not in set(tracked)
    )
    assert (tracked_bytes + extra) < 3_000_000

    sov_res = AlephUniversalMCPServer().handle_jsonrpc_request(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {"profile": "sovereign"}}
    )
    sov_tools = sov_res.get("result", {}).get("tools", [])
    assert len(sov_tools) == 12
    assert estimate_bpe_tokens(json.dumps(sov_tools, ensure_ascii=False, separators=(",", ":"))) <= 2200
    assert len(REMOTE_SOVEREIGN_SCOPES) == 8

    cold_probe = subprocess.run(
        [sys.executable, "-B", "-c", "import sys, aleph_core.engine; print('playwright' in sys.modules)"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=15,
        shell=False,
    )
    assert cold_probe.returncode == 0 and cold_probe.stdout.strip().endswith("False")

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
        for req_srv in ("el-aleph-sovereign", "forma3d", "shadcn", "supabase", "windows-mcp"):
            assert req_srv in servers
        assert "artemis" not in servers

    dockerfile_txt = (REPO_ROOT / "Dockerfile.mcp").read_text(encoding="utf-8")
    assert "10001" in dockerfile_txt and "ALEPH_RUNTIME_DIR" in dockerfile_txt
