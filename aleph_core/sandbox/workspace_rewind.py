"""Rewind total content-addressed (tracked + untracked) estilo furrow + Heartbeat Notifier deduplicado."""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import logging
import os
import re
import stat
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any, Callable, Dict, List, Optional, Tuple

from aleph_core.config import get_runtime_dir
from aleph_core.state.event_log import redact_secrets_obj, redact_secrets_text

_LOG = logging.getLogger(__name__)

DEFAULT_EXCLUDED_DIRS: frozenset[str] = frozenset({
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    "dist",
    "build",
})

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_.-]+$")


def _atomic_write_bytes(dest_path: str, raw: bytes) -> None:
    parent = os.path.dirname(dest_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp_path = os.path.join(parent, f".{os.path.basename(dest_path)}.{os.getpid()}.tmp")
    with open(tmp_path, "wb") as fh:
        fh.write(raw)
        fh.flush()
        os.fsync(fh.fileno())
    if os.path.exists(dest_path):
        try:
            os.chmod(dest_path, stat.S_IWRITE | stat.S_IREAD)
        except OSError as exc:
            _LOG.debug("chmod note on replace %s: %s", dest_path, exc)
    os.replace(tmp_path, dest_path)


def _sha256_file_bytes(path: str) -> Tuple[str, int]:
    h = hashlib.sha256()
    size = 0
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
            size += len(chunk)
    return h.hexdigest(), size


def _ensure_contained(ws_real: str, cand_path: str) -> str:
    cand_real = os.path.realpath(os.path.abspath(cand_path))
    ws_norm = os.path.normcase(ws_real)
    cand_norm = os.path.normcase(cand_real)
    try:
        common = os.path.commonpath([ws_norm, cand_norm])
    except ValueError as exc:
        raise PermissionError(f"Path escapes workspace boundary: {cand_path}") from exc
    if common != ws_norm:
        raise PermissionError(f"Path escapes workspace boundary: {cand_path}")
    return cand_real


class WorkspaceRewindManager:
    """Gestiona snapshots CAS inmutables (tracked + untracked) con restauración byte-a-byte exacta."""

    def __init__(
        self,
        store_root: Optional[str] = None,
        repo_root: Optional[str] = None,
    ) -> None:
        root = store_root if store_root else os.path.join(get_runtime_dir(repo_root), "rewind_checkpoints")
        self.store_root = os.path.realpath(os.path.abspath(root))
        self.blobs_dir = os.path.join(self.store_root, "blobs")
        self.checkpoints_dir = os.path.join(self.store_root, "checkpoints")
        os.makedirs(self.blobs_dir, exist_ok=True)
        os.makedirs(self.checkpoints_dir, exist_ok=True)

    def _manifest_path(self, checkpoint_id: str) -> str:
        cid = str(checkpoint_id or "").strip()
        if not cid or not _SAFE_ID_RE.match(cid) or ".." in cid:
            raise ValueError(f"Invalid checkpoint_id: {checkpoint_id!r}")
        return os.path.join(self.checkpoints_dir, f"{cid}.json")

    def _is_excluded_rel(self, rel_posix: str, ws_real: str, full_path: str) -> bool:
        parts = [p for p in rel_posix.split("/") if p]
        if any(p in DEFAULT_EXCLUDED_DIRS for p in parts):
            return True
        if rel_posix == ".aleph/runtime" or rel_posix.startswith(".aleph/runtime/"):
            return True
        try:
            full_norm = os.path.normcase(os.path.realpath(full_path))
            store_norm = os.path.normcase(self.store_root)
            if full_norm == store_norm or os.path.commonpath([store_norm, full_norm]) == store_norm:
                return True
        except ValueError:
            pass
        _ = ws_real
        return False

    def _scan_workspace(self, workspace_root: str) -> Tuple[Dict[str, Dict[str, Any]], str]:
        ws_real = os.path.realpath(os.path.abspath(workspace_root))
        if not os.path.isdir(ws_real):
            raise FileNotFoundError(f"Workspace root not found: {workspace_root}")

        files_map: Dict[str, Dict[str, Any]] = {}
        for cur_root, dirs, files in os.walk(ws_real, followlinks=False):
            kept_dirs: List[str] = []
            for dname in sorted(dirs):
                full_d = os.path.join(cur_root, dname)
                if os.path.islink(full_d):
                    continue
                rel_d = os.path.relpath(full_d, ws_real).replace("\\", "/")
                if self._is_excluded_rel(rel_d, ws_real, full_d):
                    continue
                kept_dirs.append(dname)
            dirs[:] = kept_dirs

            for fname in sorted(files):
                full_f = os.path.join(cur_root, fname)
                if os.path.islink(full_f):
                    continue
                rel_f = os.path.relpath(full_f, ws_real).replace("\\", "/")
                if self._is_excluded_rel(rel_f, ws_real, full_f):
                    continue
                sha, size = _sha256_file_bytes(full_f)
                files_map[rel_f] = {"sha256": sha, "size": size}

        digest_lines = [f"{rel}:{files_map[rel]['sha256']}" for rel in sorted(files_map.keys())]
        tree_sha = hashlib.sha256("\n".join(digest_lines).encode("utf-8")).hexdigest()
        return files_map, tree_sha

    def create_checkpoint(self, workspace_root: str, label: str = "") -> Dict[str, Any]:
        """Crea un snapshot CAS de todos los archivos trackeados + untracked del workspace."""
        ws_real = os.path.realpath(os.path.abspath(workspace_root))
        files_map, tree_sha = self._scan_workspace(ws_real)

        for rel, meta in files_map.items():
            blob_sha = str(meta.get("sha256", ""))
            blob_dest = os.path.join(self.blobs_dir, blob_sha)
            if not os.path.isfile(blob_dest):
                src_file = _ensure_contained(ws_real, os.path.join(ws_real, rel))
                with open(src_file, "rb") as fh:
                    _atomic_write_bytes(blob_dest, fh.read())

        now_utc = _dt.datetime.now(_dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        checkpoint_id = f"cp-{now_utc}-{tree_sha[:8]}-{uuid.uuid4().hex[:6]}"
        manifest = {
            "checkpoint_id": checkpoint_id,
            "label": str(label or "").strip(),
            "workspace_root": ws_real,
            "created_at_utc": _dt.datetime.now(_dt.timezone.utc).isoformat(),
            "file_count": len(files_map),
            "tree_sha256": tree_sha,
            "files": files_map,
        }
        mpath = self._manifest_path(checkpoint_id)
        _atomic_write_bytes(mpath, json.dumps(manifest, indent=2, ensure_ascii=False).encode("utf-8"))
        return {
            "checkpoint_id": checkpoint_id,
            "label": manifest["label"],
            "file_count": manifest["file_count"],
            "tree_sha256": tree_sha,
            "created_at_utc": manifest["created_at_utc"],
        }

    def _load_manifest(self, checkpoint_id: str) -> Dict[str, Any]:
        mpath = self._manifest_path(checkpoint_id)
        if not os.path.isfile(mpath):
            raise FileNotFoundError(f"Checkpoint not found: {checkpoint_id}")
        with open(mpath, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict) or not isinstance(data.get("files"), dict):
            raise ValueError(f"Corrupt checkpoint manifest: {checkpoint_id}")
        return data

    def diff_against_checkpoint(self, workspace_root: str, checkpoint_id: str) -> Dict[str, Any]:
        """Compara el árbol vivo actual (tracked + untracked) contra el checkpoint."""
        manifest = self._load_manifest(checkpoint_id)
        expected_files: Dict[str, Dict[str, Any]] = manifest.get("files", {})
        cur_files, cur_tree_sha = self._scan_workspace(workspace_root)

        added_untracked = sorted(rel for rel in cur_files if rel not in expected_files)
        deleted = sorted(rel for rel in expected_files if rel not in cur_files)
        modified: List[str] = []
        unchanged_count = 0

        for rel in sorted(expected_files.keys()):
            if rel not in cur_files:
                continue
            exp_sha = str(expected_files.get(rel, {}).get("sha256", ""))
            cur_sha = str(cur_files.get(rel, {}).get("sha256", ""))
            if cur_sha != exp_sha:
                modified.append(rel)
            else:
                unchanged_count += 1

        return {
            "checkpoint_id": checkpoint_id,
            "added_untracked": added_untracked,
            "modified": modified,
            "deleted": deleted,
            "unchanged_count": unchanged_count,
            "current_tree_sha256": cur_tree_sha,
            "checkpoint_tree_sha256": str(manifest.get("tree_sha256", "")),
        }

    def rewind_to_checkpoint(self, workspace_root: str, checkpoint_id: str) -> Dict[str, Any]:
        """Restaura archivos modificados/borrados byte-a-byte y elimina untracked posteriores."""
        ws_real = os.path.realpath(os.path.abspath(workspace_root))
        manifest = self._load_manifest(checkpoint_id)
        expected_files: Dict[str, Dict[str, Any]] = manifest.get("files", {})
        expected_tree_sha = str(manifest.get("tree_sha256", ""))

        cur_files, _cur_sha = self._scan_workspace(ws_real)
        untracked_removed: List[str] = []
        for rel in sorted(cur_files.keys()):
            if rel in expected_files:
                continue
            target_fp = _ensure_contained(ws_real, os.path.join(ws_real, rel))
            if os.path.isfile(target_fp):
                try:
                    os.chmod(target_fp, stat.S_IWRITE | stat.S_IREAD)
                except OSError as exc:
                    _LOG.debug("chmod note before unlink %s: %s", target_fp, exc)
                os.unlink(target_fp)
                untracked_removed.append(rel)

        # Limpiar subdirectorios vacíos residuales de abajo hacia arriba
        for cur_root, dirs, files in os.walk(ws_real, topdown=False, followlinks=False):
            if os.path.normcase(os.path.realpath(cur_root)) == os.path.normcase(ws_real):
                continue
            rel_d = os.path.relpath(cur_root, ws_real).replace("\\", "/")
            if self._is_excluded_rel(rel_d, ws_real, cur_root):
                continue
            if not dirs and not files:
                try:
                    os.rmdir(cur_root)
                except OSError as exc:
                    _LOG.debug("rmdir skipped for %s: %s", cur_root, exc)
            else:
                try:
                    if not os.listdir(cur_root):
                        os.rmdir(cur_root)
                except OSError as exc:
                    _LOG.debug("rmdir recheck skipped for %s: %s", cur_root, exc)

        files_restored: List[str] = []
        for rel, expected_meta in sorted(expected_files.items()):
            exp_sha = str(expected_meta.get("sha256", ""))
            dest_fp = _ensure_contained(ws_real, os.path.join(ws_real, rel))
            need_write = True
            if os.path.isfile(dest_fp):
                cur_sha, _sz = _sha256_file_bytes(dest_fp)
                if cur_sha == exp_sha:
                    need_write = False
            if need_write:
                blob_fp = os.path.join(self.blobs_dir, exp_sha)
                if not os.path.isfile(blob_fp):
                    raise FileNotFoundError(f"Missing CAS blob {exp_sha} for {rel}")
                with open(blob_fp, "rb") as bf:
                    _atomic_write_bytes(dest_fp, bf.read())
                files_restored.append(rel)

        _post_files, restored_tree_sha = self._scan_workspace(ws_real)
        exact_match = restored_tree_sha == expected_tree_sha
        return {
            "rolled_back": exact_match,
            "checkpoint_id": checkpoint_id,
            "files_restored": sorted(files_restored),
            "untracked_removed": sorted(untracked_removed),
            "restored_tree_sha256": restored_tree_sha,
            "expected_tree_sha256": expected_tree_sha,
            "exact_match": exact_match,
        }

    def list_checkpoints(self) -> List[Dict[str, Any]]:
        """Lista los checkpoints ordenados cronológicamente (DESC) sin cargar blobs."""
        items: List[Dict[str, Any]] = []
        if not os.path.isdir(self.checkpoints_dir):
            return items
        for fn in sorted(os.listdir(self.checkpoints_dir)):
            if not fn.endswith(".json"):
                continue
            fpath = os.path.join(self.checkpoints_dir, fn)
            try:
                with open(fpath, "r", encoding="utf-8") as fh:
                    m = json.load(fh)
                if isinstance(m, dict):
                    items.append({
                        "checkpoint_id": str(m.get("checkpoint_id", fn[:-5])),
                        "label": str(m.get("label", "")),
                        "workspace_root": str(m.get("workspace_root", "")),
                        "created_at_utc": str(m.get("created_at_utc", "")),
                        "file_count": int(m.get("file_count", 0)),
                        "tree_sha256": str(m.get("tree_sha256", "")),
                    })
            except Exception as exc:
                _LOG.debug("Skipping unreadable checkpoint manifest %s: %s", fn, exc)
        items.sort(key=lambda r: str(r.get("created_at_utc", "")), reverse=True)
        return items


def _is_safe_webhook_url(url: str) -> bool:
    parsed = urllib.parse.urlsplit(str(url or "").strip())
    host = (parsed.hostname or "").lower()
    if not host or host == "169.254.169.254":
        return False
    if parsed.scheme == "https":
        return True
    return parsed.scheme == "http" and host in ("127.0.0.1", "localhost")


def _default_json_http_sender(url: str, payload: Dict[str, Any]) -> Tuple[int, str]:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10.0) as resp:
            txt = resp.read().decode("utf-8", errors="replace")
            return int(getattr(resp, "status", 200)), txt
    except urllib.error.HTTPError as exc:
        err_txt = exc.read().decode("utf-8", errors="replace") if hasattr(exc, "read") else str(exc)
        return int(exc.code), err_txt
    except Exception as exc:
        return 0, str(exc)


class HeartbeatDaemonNotifier:
    """Notificador proactivo deduplicado (Telegram / Webhook) con 0 spam en SILENT_OK y 0 secretos."""

    def __init__(
        self,
        state_path: Optional[str] = None,
        repo_root: Optional[str] = None,
        cooldown_sec: float = 1800.0,
        telegram_bot_token: Optional[str] = None,
        telegram_chat_id: Optional[str] = None,
        webhook_url: Optional[str] = None,
        http_sender: Optional[Callable[[str, Dict[str, Any]], Tuple[int, str]]] = None,
    ) -> None:
        resolved_state = state_path if state_path else os.path.join(
            get_runtime_dir(repo_root),
            "heartbeat_notifier_state.json",
        )
        self.state_path = os.path.abspath(resolved_state)
        self.cooldown_sec = max(0.0, float(cooldown_sec))
        self._telegram_bot_token = str(
            telegram_bot_token
            if telegram_bot_token is not None
            else (os.environ.get("ALEPH_TELEGRAM_BOT_TOKEN") or "")
        ).strip()
        self.telegram_chat_id = str(
            telegram_chat_id
            if telegram_chat_id is not None
            else (os.environ.get("ALEPH_TELEGRAM_CHAT_ID") or "")
        ).strip()
        self.webhook_url = str(
            webhook_url
            if webhook_url is not None
            else (os.environ.get("ALEPH_WEBHOOK_URL") or "")
        ).strip()
        self._sender = http_sender if http_sender is not None else _default_json_http_sender

    def _load_state(self) -> Dict[str, Any]:
        if not os.path.isfile(self.state_path):
            return {"last_alert_sha256": "", "last_notified_at_epoch": 0.0, "total_alerts_sent": 0}
        try:
            with open(self.state_path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                return data
        except Exception as exc:
            _LOG.debug("Failed loading notifier state %s: %s", self.state_path, exc)
        return {"last_alert_sha256": "", "last_notified_at_epoch": 0.0, "total_alerts_sent": 0}

    def _save_state(self, state: Dict[str, Any]) -> None:
        safe_state = {
            "last_alert_sha256": str(state.get("last_alert_sha256", "")),
            "last_notified_at_epoch": float(state.get("last_notified_at_epoch", 0.0)),
            "total_alerts_sent": int(state.get("total_alerts_sent", 0)),
        }
        _atomic_write_bytes(self.state_path, json.dumps(safe_state, indent=2).encode("utf-8"))

    def check_and_notify(
        self,
        repo_root: str,
        now_epoch: Optional[float] = None,
        **heartbeat_kwargs: Any,
    ) -> Dict[str, Any]:
        """Ejecuta `run_heartbeat` y despacha alerta redactada solo en ACTION_REQUIRED sin repetir dentro del cooldown."""
        from aleph_core.evolution.meta_harness_h2 import run_heartbeat

        now_ts = float(now_epoch) if now_epoch is not None else time.time()
        hb = run_heartbeat(repo_root=repo_root, **heartbeat_kwargs)
        status = str(hb.get("status", "SILENT_OK"))
        if status == "SILENT_OK":
            return {
                "status": "SILENT_OK",
                "notified": False,
                "deduplicated": False,
                "channel": "none",
                "alert_sha256": None,
                "http_status": None,
                "heartbeat": hb,
            }

        raw_actions = hb.get("actions") if isinstance(hb.get("actions"), list) else []
        safe_actions = redact_secrets_obj(raw_actions)
        if not isinstance(safe_actions, list):
            safe_actions = [str(safe_actions)]
        alert_canonical = json.dumps(safe_actions, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        alert_sha256 = hashlib.sha256(alert_canonical.encode("utf-8")).hexdigest()

        state = self._load_state()
        prev_sha = str(state.get("last_alert_sha256", ""))
        prev_ts = float(state.get("last_notified_at_epoch", 0.0))
        if prev_sha == alert_sha256 and (now_ts - prev_ts) < self.cooldown_sec:
            return {
                "status": "ACTION_REQUIRED",
                "notified": False,
                "deduplicated": True,
                "channel": "dedup_suppressed",
                "alert_sha256": alert_sha256,
                "http_status": None,
                "heartbeat": hb,
            }

        channel = "log_only"
        sent_ok = False
        http_status: Optional[int] = None
        target_url: Optional[str] = None
        payload: Optional[Dict[str, Any]] = None

        if self._telegram_bot_token and self.telegram_chat_id:
            channel = "telegram"
            target_url = f"https://api.telegram.org/bot{self._telegram_bot_token}/sendMessage"
            summary_txt = redact_secrets_text(
                f"[El Aleph Heartbeat] ACTION_REQUIRED ({len(safe_actions)}): "
                + "; ".join(str(a) for a in safe_actions)[:600]
            )
            payload = {"chat_id": self.telegram_chat_id, "text": summary_txt}
        elif self.webhook_url and _is_safe_webhook_url(self.webhook_url):
            channel = "webhook"
            target_url = self.webhook_url
            payload = {
                "source": "el-aleph-heartbeat",
                "status": "ACTION_REQUIRED",
                "alert_sha256": alert_sha256,
                "actions": safe_actions,
            }

        if target_url is not None and payload is not None:
            sc, _resp_txt = self._sender(target_url, payload)
            http_status = int(sc)
            sent_ok = 200 <= http_status < 300
        else:
            _LOG.warning("Heartbeat ACTION_REQUIRED (log_only, sha=%s): %s", alert_sha256[:12], safe_actions)

        if sent_ok:
            state["last_alert_sha256"] = alert_sha256
            state["last_notified_at_epoch"] = now_ts
            state["total_alerts_sent"] = int(state.get("total_alerts_sent", 0)) + 1
            self._save_state(state)

        return {
            "status": "ACTION_REQUIRED",
            "notified": sent_ok,
            "deduplicated": False,
            "channel": channel,
            "alert_sha256": alert_sha256,
            "http_status": http_status,
            "heartbeat": hb,
        }

    def run_loop(
        self,
        repo_root: str,
        interval_sec: float = 60.0,
        max_ticks: int = 1,
        **heartbeat_kwargs: Any,
    ) -> List[Dict[str, Any]]:
        """Ejecuta el loop de heartbeat hasta `max_ticks` (o continuo si `max_ticks <= 0`)."""
        reports: List[Dict[str, Any]] = []
        sleep_s = max(0.0, float(interval_sec))
        limit_ticks = max(1, int(max_ticks)) if max_ticks > 0 else 1000000
        for _tick in range(limit_ticks):
            reports.append(self.check_and_notify(repo_root=repo_root, **heartbeat_kwargs))
            if max_ticks > 0 and len(reports) >= max_ticks:
                break
            if sleep_s > 0.0:
                try:
                    time.sleep(sleep_s)
                except KeyboardInterrupt:
                    break
        return reports
