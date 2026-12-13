"""Sistema nervioso autonómico 24/7 de El Aleph: pulso unificado, auto-sync, auto-rewind y daemon Windows."""
from __future__ import annotations

import datetime as _dt
import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional, Set, Tuple

from aleph_core.config import get_runtime_dir

_LOG = logging.getLogger(__name__)

_DEFAULT_EXCLUDED_WALK: frozenset[str] = frozenset({
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    "dist",
    "build",
})


def _atomic_write_json(path: str, data: Dict[str, Any]) -> None:
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp_path = os.path.join(parent, f".{os.path.basename(path)}.{os.getpid()}.tmp")
    raw = json.dumps(data, indent=2, ensure_ascii=False).encode("utf-8")
    with open(tmp_path, "wb") as fh:
        fh.write(raw)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp_path, path)


def _read_json_dict(path: str) -> Dict[str, Any]:
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            obj = json.load(fh)
        return obj if isinstance(obj, dict) else {}
    except Exception as exc:
        _LOG.debug("Failed reading JSON dict %s: %s", path, exc)
        return {}


def _pid_is_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes

            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(0x1000, False, int(pid))
            if not handle:
                return False
            try:
                exit_code = ctypes.c_ulong()
                if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                    return int(exit_code.value) == 259
                return True
            finally:
                kernel32.CloseHandle(handle)
        except Exception as exc:
            _LOG.debug("Windows PID liveness check fallback for %s: %s", pid, exc)
            return False
    try:
        os.kill(int(pid), 0)
        return True
    except OSError:
        return False


def _acquire_pulse_lock(lock_path: str, now_ts: float, stale_sec: float = 120.0) -> Tuple[bool, Optional[Dict[str, Any]]]:
    if os.path.isfile(lock_path):
        existing = _read_json_dict(lock_path)
        old_pid = int(existing.get("pid", 0) or 0)
        started_at = float(existing.get("started_at_epoch", 0.0) or 0.0)
        age = max(0.0, now_ts - started_at) if started_at > 0.0 else stale_sec
        if age < stale_sec and _pid_is_alive(old_pid):
            return False, existing
    _atomic_write_json(lock_path, {"pid": os.getpid(), "started_at_epoch": now_ts})
    return True, None


def _release_pulse_lock(lock_path: str) -> None:
    try:
        if os.path.isfile(lock_path):
            os.unlink(lock_path)
    except OSError as exc:
        _LOG.debug("Lock cleanup skipped for %s: %s", lock_path, exc)


def _prune_runtime_artifacts(
    rt_dir: str,
    keep_auto: int = 12,
    rlm_ttl_sec: float = 7.0 * 86400.0,
    now_ts: Optional[float] = None,
) -> Dict[str, int]:
    """Poda auto-* checkpoints excedentes, blobs huérfanos y workspaces RLM antiguos."""
    cur_ts = float(now_ts) if now_ts is not None else time.time()
    auto_pruned = 0
    blobs_pruned = 0
    rlm_pruned = 0

    rw_root = os.path.join(rt_dir, "rewind_checkpoints")
    cp_dir = os.path.join(rw_root, "checkpoints")
    blobs_dir = os.path.join(rw_root, "blobs")

    if os.path.isdir(cp_dir):
        auto_entries: List[Tuple[str, str]] = []
        kept_hashes: Set[str] = set()
        all_files = sorted(fn for fn in os.listdir(cp_dir) if fn.endswith(".json"))
        for fn in all_files:
            fpath = os.path.join(cp_dir, fn)
            meta = _read_json_dict(fpath)
            lbl = str(meta.get("label", ""))
            if lbl.startswith("auto-"):
                auto_entries.append((str(meta.get("created_at_utc", "")), fpath))
            else:
                files_obj = meta.get("files")
                if isinstance(files_obj, dict):
                    for fm in files_obj.values():
                        if isinstance(fm, dict) and fm.get("sha256"):
                            kept_hashes.add(str(fm.get("sha256")))

        auto_entries.sort(key=lambda item: item[0], reverse=True)
        for idx, (_ts_str, fpath) in enumerate(auto_entries):
            if idx < max(0, int(keep_auto)):
                meta = _read_json_dict(fpath)
                files_obj = meta.get("files")
                if isinstance(files_obj, dict):
                    for fm in files_obj.values():
                        if isinstance(fm, dict) and fm.get("sha256"):
                            kept_hashes.add(str(fm.get("sha256")))
            else:
                try:
                    os.unlink(fpath)
                    auto_pruned += 1
                except OSError as exc:
                    _LOG.debug("Prune auto checkpoint %s skipped: %s", fpath, exc)

        if os.path.isdir(blobs_dir):
            for bfn in os.listdir(blobs_dir):
                if bfn not in kept_hashes:
                    bfp = os.path.join(blobs_dir, bfn)
                    if os.path.isfile(bfp):
                        try:
                            os.unlink(bfp)
                            blobs_pruned += 1
                        except OSError as exc:
                            _LOG.debug("Prune orphan blob %s skipped: %s", bfp, exc)

    rlm_dir = os.path.join(rt_dir, "rlm_workspaces")
    if os.path.isdir(rlm_dir):
        for entry in os.listdir(rlm_dir):
            full_ws = os.path.join(rlm_dir, entry)
            if not os.path.isdir(full_ws):
                continue
            try:
                mtime = float(os.path.getmtime(full_ws))
                if (cur_ts - mtime) > max(60.0, float(rlm_ttl_sec)):
                    shutil.rmtree(full_ws, ignore_errors=True)
                    rlm_pruned += 1
            except OSError as exc:
                _LOG.debug("Prune RLM workspace %s skipped: %s", full_ws, exc)

    return {
        "auto_checkpoints_pruned": auto_pruned,
        "orphan_blobs_pruned": blobs_pruned,
        "rlm_workspaces_pruned": rlm_pruned,
    }


def run_autonomic_pulse(
    repo_root: str,
    sync_cloud: bool = True,
    notify: bool = True,
    prune_runtime: bool = True,
    check_docker: bool = False,
    now_epoch: Optional[float] = None,
    cloud_client: Optional[Any] = None,
    notifier: Optional[Any] = None,
    skills_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """Ejecuta un ciclo autonómico completo (0 LLM calls) con lockfile, instintos, Beads, cloud y poda."""
    t0 = time.perf_counter()
    now_ts = float(now_epoch) if now_epoch is not None else time.time()
    repo_abs = os.path.realpath(os.path.abspath(repo_root))
    rt_dir = get_runtime_dir(repo_abs)
    lock_path = os.path.join(rt_dir, "autonomic_pulse.lock")
    state_path = os.path.join(rt_dir, "autonomic_state.json")

    acquired, holder = _acquire_pulse_lock(lock_path, now_ts)
    if not acquired:
        return {
            "status": "SKIPPED_LOCKED",
            "reason": "another_pulse_active",
            "holder": holder or {},
            "llm_calls": 0,
            "state_path": state_path,
        }

    try:
        from aleph_core.evolution.meta_harness_h2 import GraduatedInstinctRegistry, run_heartbeat
        from aleph_core.memory.cloud_sync import BitemporalMemoryGraph, SupabaseCloudSyncClient
        from aleph_core.sandbox.driver import detect_docker_backend
        from aleph_core.sandbox.workspace_rewind import HeartbeatDaemonNotifier
        from aleph_core.security.immutable_boundary import compute_boundary_manifest

        prev_state = _read_json_dict(state_path)
        current_layer0_sha = str(compute_boundary_manifest(repo_abs).get("root_sha256", ""))
        expected_sha = str(prev_state.get("last_layer0_sha256") or current_layer0_sha)

        beads_path = os.path.join(repo_abs, ".aleph", "beads.jsonl")
        inst_db_path = os.path.join(rt_dir, "instincts.db")
        wiki_dir = os.path.join(repo_abs, ".aleph", "wiki")

        # Paso 2 y 3 (ciclo de vida local pre-heartbeat para reflejar estado fresco en el reporte del pulso)
        instincts_promoted: List[Dict[str, Any]] = []
        instincts_decayed: List[Dict[str, Any]] = []
        if os.path.isfile(inst_db_path):
            reg = GraduatedInstinctRegistry(db_path=inst_db_path)
            instincts_promoted = reg.promote_ready_instincts(threshold=0.80)
            instincts_decayed = reg.decay_stale_instincts(stale_days=14)

        leases_reclaimed: List[str] = []
        if os.path.isfile(beads_path):
            from aleph_core.autonomous.task_graph import SovereignTaskGraph

            tg = SovereignTaskGraph(beads_path)
            leases_reclaimed = tg.reclaim_expired_leases()

        # Paso 1: Salud & Capa 0 (Heartbeat + Notifier)
        hb_kwargs: Dict[str, Any] = {
            "expected_boundary_sha": expected_sha,
            "beads_path": beads_path if os.path.isfile(beads_path) else None,
            "instincts_db_path": inst_db_path if os.path.isfile(inst_db_path) else None,
            "wiki_dir": wiki_dir if os.path.isdir(wiki_dir) else None,
        }
        if notify:
            active_notifier = notifier if notifier is not None else HeartbeatDaemonNotifier(repo_root=repo_abs)
            hb_res = active_notifier.check_and_notify(repo_abs, now_epoch=now_ts, **hb_kwargs)
        else:
            hb_res = run_heartbeat(repo_root=repo_abs, **hb_kwargs)

        cloud_sync_res: Dict[str, Any] = {"synced": False, "mode": "disabled"}
        last_sync_epoch = float(prev_state.get("last_sync_epoch", 0.0) or 0.0)
        last_sync_ok = bool(prev_state.get("last_sync_ok", False))
        disable_sync = os.environ.get("ALEPH_DISABLE_AUTO_SYNC", "").strip() in ("1", "true", "TRUE")
        if sync_cloud and not disable_sync:
            client = cloud_client if cloud_client is not None else SupabaseCloudSyncClient()
            if client.is_configured():
                try:
                    reg_sync = GraduatedInstinctRegistry(db_path=inst_db_path)
                    graph_sync = BitemporalMemoryGraph(repo_root=repo_abs)
                    i_res = client.sync_instincts(reg_sync)
                    f_res = client.sync_temporal_facts(graph_sync)
                    sync_ok = bool(i_res.get("synced") or f_res.get("synced"))
                    cloud_sync_res = {
                        "synced": sync_ok,
                        "instincts_sync": i_res,
                        "facts_sync": f_res,
                    }
                    last_sync_epoch = now_ts
                    last_sync_ok = sync_ok
                except Exception as exc:
                    _LOG.debug("Autonomic cloud sync deferred cleanly: %s", exc)
                    cloud_sync_res = {"synced": False, "error": str(exc)}
                    last_sync_ok = False
            else:
                cloud_sync_res = {"synced": False, "mode": "offline_local_only"}

        pruned = (
            _prune_runtime_artifacts(rt_dir, keep_auto=12, now_ts=now_ts)
            if prune_runtime
            else {"auto_checkpoints_pruned": 0, "orphan_blobs_pruned": 0, "rlm_workspaces_pruned": 0}
        )

        docker_status: Optional[Dict[str, Any]] = None
        if check_docker:
            docker_status = detect_docker_backend(auto_start_wsl_docker=True)

        home_dir = os.path.expanduser("~")
        target_skills = skills_dir or os.path.join(home_dir, ".gemini", "config", "skills")
        skills_sc: Dict[str, Any] = {"passed": True, "skipped": True, "skills_dir": target_skills}
        if os.path.isdir(target_skills):
            try:
                from aleph_core.security.supply_chain_and_reach import SkillSpectorAuditor

                global_cache = os.path.join(home_dir, ".aleph", "skillspector_global_cache.json") if skills_dir is None else None
                skills_sc = SkillSpectorAuditor.scan_if_changed(target_skills, cache_path=global_cache, repo_root=repo_abs)
            except Exception as exc:
                _LOG.warning("skills_supply_chain check warning: %s", exc)
                skills_sc = {"passed": False, "error": str(exc), "skills_dir": target_skills}

        hb_status = str(hb_res.get("status", "SILENT_OK"))
        if not skills_sc.get("passed", True):
            hb_status = "ACTION_REQUIRED"
            alerts = hb_res.setdefault("alerts", [])
            if isinstance(alerts, list):
                alerts.append("P0_SKILLS_SUPPLY_CHAIN_CRITICAL")

        omniscient_hyg: Dict[str, Any] = {"clean": True, "canary_passed": True}
        try:
            from aleph_core.omniscient.research_security import check_supply_chain_hygiene
            from aleph_core.omniscient.council_taste_goodhart import CanaryControlPair, CrossDisciplinaryDesignTranslator, audit_canaries

            sc_hyg = check_supply_chain_hygiene()
            can_path = os.path.join(home_dir, ".aleph", "omniscient", "canaries", "canary_kronos01_v4.json")
            can_ok = True
            if os.path.isfile(can_path):
                can_obj = CanaryControlPair(**json.loads(Path(can_path).read_text(encoding="utf-8")))
                can_res = audit_canaries([can_obj], lambda p: float(CrossDisciplinaryDesignTranslator.audit_artifact(p).get("score", 0.0)))
                can_ok = bool(can_res.get("passed", False))
            omniscient_hyg = {"clean": bool(sc_hyg.get("clean")) and can_ok, "supply_chain": sc_hyg, "canary_passed": can_ok}
        except Exception as exc:
            _LOG.warning("omniscient_hygiene warning: %s", exc)
            omniscient_hyg = {"clean": False, "error": str(exc)}
        if not omniscient_hyg.get("clean", False):
            hb_status = "ACTION_REQUIRED"
            alerts = hb_res.setdefault("alerts", [])
            if isinstance(alerts, list):
                alerts.append("P0_OMNISCIENT_HYGIENE_BREACH")
        new_state = {
            "last_pulse_utc": _dt.datetime.fromtimestamp(now_ts, tz=_dt.timezone.utc).isoformat(),
            "last_pulse_epoch": now_ts,
            "last_sync_epoch": last_sync_epoch,
            "last_sync_ok": last_sync_ok,
            "total_pulses": int(prev_state.get("total_pulses", 0) or 0) + 1,
            "last_heartbeat_status": hb_status,
            "last_layer0_sha256": current_layer0_sha,
            "auto_checkpoints_pruned": int(prev_state.get("auto_checkpoints_pruned", 0) or 0) + int(pruned.get("auto_checkpoints_pruned", 0)),
            "instincts_promoted_total": int(prev_state.get("instincts_promoted_total", 0) or 0) + len(instincts_promoted),
            "leases_reclaimed_total": int(prev_state.get("leases_reclaimed_total", 0) or 0) + len(leases_reclaimed),
        }
        _atomic_write_json(state_path, new_state)

        return {
            "status": hb_status,
            "duration_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "llm_calls": 0,
            "heartbeat": hb_res,
            "instincts_promoted": len(instincts_promoted),
            "instincts_decayed": len(instincts_decayed),
            "leases_reclaimed": len(leases_reclaimed),
            "cloud_sync": cloud_sync_res,
            "pruned": pruned,
            "docker_status": docker_status,
            "skills_supply_chain": skills_sc,
            "omniscient_hygiene": omniscient_hyg,
            "state_path": state_path,
        }
    finally:
        _release_pulse_lock(lock_path)


def trigger_background_sync(
    repo_root: str,
    reason: str = "hook",
    cooldown_sec: Optional[float] = None,
    now_epoch: Optional[float] = None,
) -> Dict[str, Any]:
    """Dispara pulso/sync desacoplado e invisible en < 2 ms sin bloquear hooks ni turno."""
    if os.environ.get("ALEPH_DISABLE_AUTO_SYNC", "").strip() in ("1", "true", "TRUE"):
        return {"triggered": False, "reason": "disabled_by_env"}

    from aleph_core.memory.cloud_sync import SupabaseCloudSyncClient

    if not SupabaseCloudSyncClient().is_configured():
        return {"triggered": False, "reason": "cloud_not_configured"}

    now_ts = float(now_epoch) if now_epoch is not None else time.time()
    raw_cd = os.environ.get("ALEPH_AUTO_SYNC_COOLDOWN_SEC", "90").strip()
    eff_cooldown = float(cooldown_sec) if cooldown_sec is not None else float(raw_cd or "90")
    repo_abs = os.path.realpath(os.path.abspath(repo_root))
    rt_dir = get_runtime_dir(repo_abs)
    state_path = os.path.join(rt_dir, "autonomic_state.json")
    state = _read_json_dict(state_path)
    last_sync_epoch = float(state.get("last_sync_epoch", 0.0) or 0.0)
    if (now_ts - last_sync_epoch) < max(0.0, eff_cooldown):
        return {"triggered": False, "reason": "cooldown_active"}

    state["last_sync_epoch"] = now_ts
    _atomic_write_json(state_path, state)

    cli_path = os.path.join(repo_abs, "aleph_cli.py")
    cmd = [sys.executable, "-B", cli_path, "autonomic", "pulse", "--no-notify"]
    popen_kwargs: Dict[str, Any] = {
        "cwd": repo_abs,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
        "shell": False,
    }
    if os.name == "nt":
        popen_kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.DETACHED_PROCESS
    else:
        popen_kwargs["start_new_session"] = True

    try:
        proc = subprocess.Popen(cmd, **popen_kwargs)
        return {"triggered": True, "pid": int(proc.pid), "reason": reason}
    except Exception as exc:
        _LOG.debug("Background sync spawn failed: %s", exc)
        return {"triggered": False, "reason": f"spawn_error:{exc}"}


def _fast_count_workspace_files(ws_real: str, max_files: int) -> Tuple[int, bool]:
    count = 0
    for cur_root, dirs, files in os.walk(ws_real, followlinks=False):
        dirs[:] = [
            d for d in dirs
            if d not in _DEFAULT_EXCLUDED_WALK
            and not os.path.islink(os.path.join(cur_root, d))
        ]
        if os.path.basename(cur_root) == "runtime" and os.path.basename(os.path.dirname(cur_root)) == ".aleph":
            continue
        count += len(files)
        if count > max_files:
            return count, True
    return count, False


def ensure_auto_rewind_checkpoint(
    workspace_root: str,
    repo_root: str,
    session_id: str = "",
    cooldown_sec: Optional[float] = None,
    max_files: int = 250,
    now_epoch: Optional[float] = None,
) -> Dict[str, Any]:
    """Toma checkpoint CAS automático throttled antes de mutar archivos reales en workspace."""
    if os.environ.get("ALEPH_DISABLE_AUTO_REWIND", "").strip() in ("1", "true", "TRUE"):
        return {"created": False, "reason": "disabled_by_env"}

    if not workspace_root or not os.path.isdir(workspace_root):
        return {"created": False, "reason": "workspace_not_found"}

    ws_real = os.path.realpath(os.path.abspath(workspace_root))
    if os.path.dirname(ws_real) == ws_real:
        return {"created": False, "reason": "disk_root_forbidden"}

    now_ts = float(now_epoch) if now_epoch is not None else time.time()
    raw_cd = os.environ.get("ALEPH_AUTO_REWIND_COOLDOWN_SEC", "300").strip()
    eff_cooldown = float(cooldown_sec) if cooldown_sec is not None else float(raw_cd or "300")
    rt_dir = get_runtime_dir(repo_root)
    rw_state_path = os.path.join(rt_dir, "auto_rewind_state.json")
    rw_state = _read_json_dict(rw_state_path)
    ws_key = os.path.normcase(ws_real)
    ws_rec = rw_state.get(ws_key)
    if isinstance(ws_rec, dict):
        prev_ts = float(ws_rec.get("ts", 0.0) or 0.0)
        if (now_ts - prev_ts) < max(0.0, eff_cooldown):
            return {
                "created": False,
                "reason": "cooldown_active",
                "last_checkpoint_id": ws_rec.get("checkpoint_id"),
            }

    file_count, exceeded = _fast_count_workspace_files(ws_real, max_files=max_files)
    if exceeded or file_count == 0:
        reason = "workspace_too_large_for_inline_hook" if exceeded else "empty_workspace"
        return {"created": False, "reason": reason}

    from aleph_core.sandbox.workspace_rewind import WorkspaceRewindManager

    slug = re.sub(r"[^A-Za-z0-9_-]+", "_", str(session_id or "")).strip("_")[:20] or "turn"
    mgr = WorkspaceRewindManager(repo_root=repo_root)
    cp = mgr.create_checkpoint(ws_real, label=f"auto-{slug}")
    _prune_runtime_artifacts(rt_dir, keep_auto=12, now_ts=now_ts)

    rw_state[ws_key] = {
        "ts": now_ts,
        "checkpoint_id": cp.get("checkpoint_id"),
        "tree_sha256": cp.get("tree_sha256"),
    }
    _atomic_write_json(rw_state_path, rw_state)
    return {
        "created": True,
        "checkpoint_id": cp.get("checkpoint_id"),
        "tree_sha256": cp.get("tree_sha256"),
        "files_captured": int(cp.get("file_count", 0)),
    }


def _vbs_escape(value: str) -> str:
    return value.replace('"', '""')


def install_windows_autonomic_daemon(
    repo_root: str,
    interval_minutes: int = 15,
    task_name: str = "ElAlephAutonomicPulse",
    dry_run: bool = False,
) -> Dict[str, Any]:
    """Instala tarea programada silenciosa en Windows (schtasks nivel usuario + lanzador VBS oculto)."""
    repo_abs = os.path.realpath(os.path.abspath(repo_root))
    rt_dir = get_runtime_dir(repo_abs)
    os.makedirs(rt_dir, exist_ok=True)
    vbs_path = os.path.join(rt_dir, "aleph_autonomic_launcher.vbs")
    cli_path = os.path.join(repo_abs, "aleph_cli.py")
    interval = max(1, int(interval_minutes))

    run_cmd = f'"{sys.executable}" -B "{cli_path}" autonomic pulse'
    vbs_content = (
        'Set sh = CreateObject("WScript.Shell")\n'
        f'sh.Run "{_vbs_escape(run_cmd)}", 0, False\n'
    )
    with open(vbs_path, "w", encoding="utf-8") as fh:
        fh.write(vbs_content)

    schtasks_cmd = [
        "schtasks.exe",
        "/Create",
        "/SC",
        "MINUTE",
        "/MO",
        str(interval),
        "/TN",
        str(task_name),
        "/TR",
        f'wscript.exe "{vbs_path}"',
        "/F",
    ]
    if dry_run:
        return {
            "installed": True,
            "dry_run": True,
            "task_name": task_name,
            "interval_minutes": interval,
            "launcher_vbs": vbs_path,
            "command": schtasks_cmd,
        }

    proc = subprocess.run(schtasks_cmd, capture_output=True, text=True, timeout=10, shell=False)
    q_proc = subprocess.run(
        ["schtasks.exe", "/Query", "/TN", str(task_name), "/FO", "LIST"],
        capture_output=True,
        text=True,
        timeout=10,
        shell=False,
    )
    return {
        "installed": proc.returncode == 0 and q_proc.returncode == 0,
        "dry_run": False,
        "task_name": task_name,
        "interval_minutes": interval,
        "launcher_vbs": vbs_path,
        "command": schtasks_cmd,
        "create_rc": proc.returncode,
        "query_rc": q_proc.returncode,
        "query_output": (q_proc.stdout or q_proc.stderr).strip()[:600],
    }


def uninstall_windows_autonomic_daemon(task_name: str = "ElAlephAutonomicPulse") -> Dict[str, Any]:
    """Desinstala limpiamente la tarea programada de usuario sin requerir elevación."""
    proc = subprocess.run(
        ["schtasks.exe", "/Delete", "/TN", str(task_name), "/F"],
        capture_output=True,
        text=True,
        timeout=10,
        shell=False,
    )
    return {
        "uninstalled": proc.returncode == 0,
        "task_name": task_name,
        "returncode": proc.returncode,
        "output": (proc.stdout or proc.stderr).strip()[:400],
    }


def get_autonomic_daemon_status(
    repo_root: str,
    task_name: str = "ElAlephAutonomicPulse",
) -> Dict[str, Any]:
    """Reporta estado real de la tarea programada, pulso autonómico, Supabase y Docker WSL2."""
    from aleph_core.memory.cloud_sync import SupabaseCloudSyncClient
    from aleph_core.sandbox.driver import detect_docker_backend

    repo_abs = os.path.realpath(os.path.abspath(repo_root))
    rt_dir = get_runtime_dir(repo_abs)
    state_path = os.path.join(rt_dir, "autonomic_state.json")
    state = _read_json_dict(state_path)

    sched_registered = False
    sched_info = ""
    if os.name == "nt" and shutil.which("schtasks"):
        try:
            q = subprocess.run(
                ["schtasks.exe", "/Query", "/TN", str(task_name), "/FO", "LIST"],
                capture_output=True,
                text=True,
                timeout=6,
                shell=False,
            )
            sched_registered = q.returncode == 0
            sched_info = (q.stdout or q.stderr).strip()[:400]
        except Exception as exc:
            sched_info = str(exc)

    return {
        "task_name": task_name,
        "daemon_registered": sched_registered,
        "schtasks_summary": sched_info,
        "autonomic_state": state,
        "supabase_configured": SupabaseCloudSyncClient().is_configured(),
        "docker": detect_docker_backend(auto_start_wsl_docker=False),
    }
