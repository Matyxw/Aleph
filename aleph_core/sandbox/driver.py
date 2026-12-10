"""
aleph_core/sandbox/driver.py
Sandbox Soberano Pluggable de Ejecución Desatendida (Superación de OpenHands).
Soporta:
1. DockerSandboxDriver (isolation_tier="DOCKER_CONTAINER"): --network none, límites CPU/RAM/PIDs, docker kill garantizado.
2. IsolatedWorktreeProcessDriver (isolation_tier="PROCESS_WORKTREE"): git worktree efímero en disco,
   aislamiento estricto de HOME/TMP/TEMP y bloqueo total de secretos del host, pre-chequeo AegisShield y
   terminación dura de árbol de procesos (taskkill /F /T /PID en Windows).
"""
from __future__ import annotations

import hashlib
import logging
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from dataclasses import asdict, dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

from aleph_core.security.aegis_shield import AegisShield

_LOG = logging.getLogger(__name__)


_WINDOWS_DRIVE_RE = re.compile(r"^([A-Za-z]):(?:[\\/](.*))?$")


def _decode_wsl_bytes(raw: bytes) -> str:
    """Decodifica salida de wsl.exe en Windows (UTF-16LE o UTF-8) sin bytes nulos ni BOM."""
    if not raw:
        return ""
    if b"\x00" in raw:
        return raw.decode("utf-16-le", errors="ignore").lstrip("\ufeff").replace("\x00", "")
    return raw.decode("utf-8", errors="ignore").lstrip("\ufeff")


def _parse_wsl_list_verbose(raw_output: Union[str, bytes]) -> List[Dict[str, Any]]:
    """Parsea la salida de `wsl --list --verbose` preservando distro default y versión WSL."""
    text = _decode_wsl_bytes(raw_output) if isinstance(raw_output, bytes) else raw_output
    distros: List[Dict[str, Any]] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.upper().startswith("NAME"):
            continue
        is_default = stripped.startswith("*")
        if is_default:
            stripped = stripped[1:].strip()
        parts = stripped.split()
        if len(parts) >= 3 and parts[-1].isdigit():
            distros.append({
                "name": " ".join(parts[:-2]),
                "state": parts[-2],
                "version": int(parts[-1]),
                "default": is_default,
            })
    return distros


def windows_path_to_wsl(raw_path: str) -> str:
    """Traduce rutas Windows (`C:\\...`) a `/mnt/c/...` bloqueando bytes nulos y NTFS ADS."""
    val = str(raw_path or "").strip()
    if not val or "\x00" in val:
        raise ValueError("WSL path cannot be empty or contain NUL bytes")
    if val.startswith("/"):
        norm_posix = re.sub(r"/+", "/", val.replace("\\", "/"))
        if ":" in norm_posix:
            raise ValueError("NTFS ADS syntax forbidden in WSL path")
        return norm_posix

    m = _WINDOWS_DRIVE_RE.match(val)
    if m:
        drive = m.group(1).lower()
        rest_raw = m.group(2) or ""
        if ":" in rest_raw:
            raise ValueError("NTFS ADS syntax forbidden in WSL path")
        rest = rest_raw.replace("\\", "/").strip("/")
        return f"/mnt/{drive}/{rest}" if rest else f"/mnt/{drive}"

    if ":" in val:
        raise ValueError("NTFS ADS syntax forbidden in WSL path")
    return val.replace("\\", "/")


def detect_docker_backend(
    timeout_sec: float = 4.0,
    auto_start_wsl_docker: bool = False,
) -> Dict[str, Any]:
    """Detecta de forma honesta Docker nativo o Docker Engine en WSL 2 (con auto-curación opcional)."""
    should_auto_start = bool(auto_start_wsl_docker) or (
        os.environ.get("ALEPH_AUTO_START_WSL_DOCKER", "").strip() == "1"
    )
    docker_bin = shutil.which("docker")
    if docker_bin:
        try:
            proc = subprocess.run(
                [docker_bin, "info", "--format", "{{.ServerVersion}}"],
                capture_output=True,
                text=True,
                timeout=timeout_sec,
                shell=False,
            )
            if proc.returncode == 0:
                return {
                    "available": True,
                    "backend": "native",
                    "wsl_distro": None,
                    "wsl_use_root": False,
                    "server_version": proc.stdout.strip(),
                    "isolation_tier": "DOCKER_CONTAINER",
                    "wsl_distros_detected": [],
                    "auto_started": False,
                }
        except Exception as exc:
            _LOG.debug("Native Docker probe failed cleanly: %s", exc)

    distros: List[Dict[str, Any]] = []
    wsl_bin = shutil.which("wsl")
    if os.name == "nt" and wsl_bin:
        try:
            lv = subprocess.run(
                [wsl_bin, "--list", "--verbose"],
                capture_output=True,
                timeout=timeout_sec,
                shell=False,
            )
            distros = _parse_wsl_list_verbose(lv.stdout + b"\n" + lv.stderr)
        except Exception as exc:
            _LOG.debug("WSL list probe skipped cleanly: %s", exc)

        wsl2_candidates = [d for d in distros if int(d.get("version", 0)) == 2]
        wsl2_candidates.sort(
            key=lambda d: (
                bool(d.get("default", False)),
                str(d.get("state", "")).lower() == "running",
            ),
            reverse=True,
        )
        for distro in wsl2_candidates:
            dname = str(distro.get("name", ""))
            state_str = str(distro.get("state", "")).lower()
            probe_timeout = max(float(timeout_sec), 12.0 if state_str != "running" else float(timeout_sec))
            for use_root in (False, True):
                prefix = [wsl_bin, "-d", dname] + (["-u", "root"] if use_root else []) + ["--"]
                try:
                    info_proc = subprocess.run(
                        prefix + ["docker", "info", "--format", "{{.ServerVersion}}"],
                        capture_output=True,
                        timeout=probe_timeout,
                        shell=False,
                    )
                    if info_proc.returncode == 0:
                        ver_out = _decode_wsl_bytes(info_proc.stdout).strip()
                        return {
                            "available": True,
                            "backend": "wsl2",
                            "wsl_distro": dname,
                            "wsl_use_root": use_root,
                            "server_version": ver_out,
                            "isolation_tier": "WSL2_DOCKER_CONTAINER",
                            "wsl_distros_detected": distros,
                            "auto_started": False,
                        }
                except Exception as exc:
                    _LOG.debug("WSL2 Docker probe in '%s' (root=%s) failed: %s", dname, use_root, exc)

            if should_auto_start:
                root_prefix = [wsl_bin, "-d", dname, "-u", "root", "--"]
                try:
                    which_d = subprocess.run(
                        root_prefix + ["which", "dockerd"],
                        capture_output=True,
                        timeout=probe_timeout,
                        shell=False,
                    )
                    if which_d.returncode == 0:
                        subprocess.run(
                            root_prefix + ["service", "docker", "start"],
                            capture_output=True,
                            timeout=max(10.0, probe_timeout),
                            shell=False,
                        )
                        recheck = subprocess.run(
                            root_prefix + ["docker", "info", "--format", "{{.ServerVersion}}"],
                            capture_output=True,
                            timeout=probe_timeout,
                            shell=False,
                        )
                        if recheck.returncode == 0:
                            ver_out = _decode_wsl_bytes(recheck.stdout).strip()
                            return {
                                "available": True,
                                "backend": "wsl2",
                                "wsl_distro": dname,
                                "wsl_use_root": True,
                                "server_version": ver_out,
                                "isolation_tier": "WSL2_DOCKER_CONTAINER",
                                "wsl_distros_detected": distros,
                                "auto_started": True,
                            }
                except Exception as exc:
                    _LOG.debug("WSL2 Docker auto-start in '%s' failed: %s", dname, exc)

    return {
        "available": False,
        "backend": "none",
        "wsl_distro": None,
        "wsl_use_root": False,
        "server_version": None,
        "isolation_tier": "PROCESS_WORKTREE",
        "wsl_distros_detected": distros,
        "auto_started": False,
    }


SAFE_HOST_ENV_ALLOWLIST = frozenset({
    "SYSTEMROOT",
    "WINDIR",
    "COMSPEC",
    "PATHEXT",
    "PATH",
    "OS",
    "NUMBER_OF_PROCESSORS",
    "PROCESSOR_ARCHITECTURE",
    "PROCESSOR_IDENTIFIER",
    "LANG",
    "LC_ALL",
})

_SECRET_ENV_KEY_RE = re.compile(
    r"(?:SECRET|TOKEN|API_KEY|_KEY|PASSWORD|PASSWD|CREDENTIAL|PRIVATE|AUTH0_|SUPABASE_|AWS_)",
    re.IGNORECASE,
)


@dataclass
class SandboxResult:
    exit_code: int
    stdout: str
    stderr: str
    duration_ms: float
    isolation_tier: str
    timed_out: bool
    killed_processes: int
    artifacts_cas_sha256: str
    command: str
    worktree_clean: bool = True
    blocked_by_aegis: bool = False
    aegis_reason: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _hash_workspace_cas(workspace_dir: Path) -> str:
    """Calcula el hash CAS SHA-256 determinista del contenido del workspace excluyendo metadatos efímeros."""
    ignored_parts = {".git", "__pycache__", ".pytest_cache", ".sandbox_home", ".sandbox_tmp"}
    if not workspace_dir.exists():
        return hashlib.sha256(b"").hexdigest()
    entries: List[str] = []
    for fpath in sorted(workspace_dir.rglob("*")):
        if not fpath.is_file():
            continue
        if set(fpath.parts) & ignored_parts:
            continue
        rel = fpath.relative_to(workspace_dir).as_posix()
        digest = hashlib.sha256(fpath.read_bytes()).hexdigest()
        entries.append(f"{rel}:{digest}")
    return hashlib.sha256("\n".join(entries).encode("utf-8")).hexdigest()


def _format_cmd_display(command: Union[str, Sequence[str]]) -> str:
    if isinstance(command, str):
        return command
    return " ".join(str(x) for x in command)


def _build_isolated_env(
    sandbox_root: Path,
    env_allowlist: Optional[Dict[str, str]] = None,
) -> Dict[str, str]:
    home_dir = sandbox_root / ".sandbox_home"
    tmp_dir = sandbox_root / ".sandbox_tmp"
    home_dir.mkdir(parents=True, exist_ok=True)
    tmp_dir.mkdir(parents=True, exist_ok=True)

    clean_env: Dict[str, str] = {}
    for key in SAFE_HOST_ENV_ALLOWLIST:
        val = os.environ.get(key)
        if val is not None:
            clean_env[key] = val

    clean_env.update({
        "HOME": str(home_dir),
        "USERPROFILE": str(home_dir),
        "TMP": str(tmp_dir),
        "TEMP": str(tmp_dir),
        "TMPDIR": str(tmp_dir),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUNBUFFERED": "1",
    })
    if isinstance(env_allowlist, dict):
        for k, v in env_allowlist.items():
            k_str = str(k)
            if _SECRET_ENV_KEY_RE.search(k_str):
                continue
            clean_env[k_str] = str(v)
    return clean_env


class DockerSandboxDriver:
    """Driver endurecido basado en contenedores Docker (nativo o WSL2) con rootfs RO y sin capacidades."""

    def __init__(
        self,
        image: str = "python:3.12-slim",
        cpus: str = "1.0",
        memory: str = "512m",
        pids_limit: int = 64,
        backend: str = "auto",
        wsl_distro: Optional[str] = None,
        wsl_use_root: bool = False,
        read_only_rootfs: bool = True,
        drop_all_caps: bool = True,
        tmpfs_size_mb: int = 128,
    ):
        self.image = image
        self.cpus = cpus
        self.memory = memory
        self.pids_limit = max(8, int(pids_limit))
        self.read_only_rootfs = bool(read_only_rootfs)
        self.drop_all_caps = bool(drop_all_caps)
        self.tmpfs_size_mb = max(16, int(tmpfs_size_mb))

        req_backend = str(backend or "auto").strip().lower()
        if req_backend == "auto":
            detected = detect_docker_backend()
            if detected.get("backend") == "wsl2":
                self.backend = "wsl2"
                self.wsl_distro = wsl_distro or detected.get("wsl_distro")
                self.wsl_use_root = bool(wsl_use_root or detected.get("wsl_use_root", False))
            else:
                self.backend = "native"
                self.wsl_distro = wsl_distro
                self.wsl_use_root = bool(wsl_use_root)
        else:
            self.backend = req_backend
            self.wsl_distro = wsl_distro
            self.wsl_use_root = bool(wsl_use_root)

    @property
    def isolation_tier(self) -> str:
        return "WSL2_DOCKER_CONTAINER" if self.backend == "wsl2" else "DOCKER_CONTAINER"

    @staticmethod
    def is_available() -> bool:
        return bool(detect_docker_backend().get("available", False))

    def _docker_cmd_prefix(self) -> List[str]:
        if self.backend == "wsl2":
            distro = str(self.wsl_distro or "Ubuntu")
            prefix = ["wsl", "-d", distro]
            if self.wsl_use_root:
                prefix.extend(["-u", "root"])
            prefix.extend(["--", "docker"])
            return prefix
        return ["docker"]

    def build_docker_command(
        self,
        container_name: Union[str, Path],
        worktree_dir: Union[str, Path, Sequence[str]],
        command: Union[str, Sequence[str]],
        env_allowlist: Optional[Dict[str, str]] = None,
    ) -> List[str]:
        cname = str(container_name)
        wt_str = str(worktree_dir)
        wt_resolved = str(Path(wt_str).resolve()) if not wt_str.startswith("/mnt/") else wt_str
        mount_src = windows_path_to_wsl(wt_resolved) if self.backend == "wsl2" else wt_resolved

        cmd_list: List[str] = self._docker_cmd_prefix() + [
            "run",
            "--rm",
            "--name",
            cname,
            "--network",
            "none",
        ]
        if self.read_only_rootfs:
            cmd_list.extend([
                "--read-only",
                "--tmpfs",
                f"/tmp:rw,noexec,nosuid,size={self.tmpfs_size_mb}m",
            ])
        if self.drop_all_caps:
            cmd_list.extend([
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges:true",
            ])
        cmd_list.extend([
            "--cpus",
            str(self.cpus),
            "--memory",
            str(self.memory),
            "--pids-limit",
            str(self.pids_limit),
            "-e",
            "HOME=/tmp",
            "-e",
            "TMPDIR=/tmp",
            "-e",
            "PYTHONDONTWRITEBYTECODE=1",
            "-e",
            "PYTHONUNBUFFERED=1",
            "-e",
            "ALEPH_RUNTIME_DIR=/tmp/aleph_runtime",
        ])
        if isinstance(env_allowlist, dict):
            for k, v in sorted(env_allowlist.items()):
                if not _SECRET_ENV_KEY_RE.search(str(k)):
                    cmd_list.extend(["-e", f"{k}={v}"])

        cmd_str = command if isinstance(command, str) else " ".join(shlex.quote(str(x)) for x in command)
        host_py = sys.executable or ""
        if host_py and (os.name == "nt" or self.backend == "wsl2"):
            for variant in (f'"{host_py}"', f"'{host_py}'", shlex.quote(host_py), host_py):
                if variant in cmd_str:
                    cmd_str = cmd_str.replace(variant, "python3")
        cmd_list.extend([
            "-v",
            f"{mount_src}:/workspace:rw",
            "-w",
            "/workspace",
            self.image,
            "sh",
            "-c",
            cmd_str,
        ])
        return cmd_list

    def _cleanup_container(self, container_name: str) -> None:
        try:
            subprocess.run(
                self._docker_cmd_prefix() + ["rm", "-f", container_name],
                capture_output=True,
                timeout=5,
                shell=False,
            )
        except Exception as exc:
            _LOG.debug("Docker container cleanup (%s) skipped: %s", container_name, exc)

    def execute(
        self,
        repo_dir: Path,
        command: Union[str, Sequence[str]],
        timeout_sec: float = 30.0,
        env_allowlist: Optional[Dict[str, str]] = None,
        overlay_files: Optional[Dict[str, str]] = None,
    ) -> SandboxResult:
        cmd_str = _format_cmd_display(command)
        t0 = time.perf_counter()
        sec = AegisShield.scan_text(cmd_str)
        if not sec.safe:
            reason = sec.findings[0].rule_id if sec.findings else "AEGIS_BLOCKED"
            return SandboxResult(
                exit_code=126,
                stdout="",
                stderr=f"Blocked by AegisShield: {reason}",
                duration_ms=round((time.perf_counter() - t0) * 1000.0, 3),
                isolation_tier=self.isolation_tier,
                timed_out=False,
                killed_processes=0,
                artifacts_cas_sha256="",
                command=cmd_str,
                worktree_clean=True,
                blocked_by_aegis=True,
                aegis_reason=reason,
            )

        if not self.is_available():
            raise RuntimeError("Docker daemon is not available on this host")

        repo_path = Path(repo_dir).resolve()
        container_name = f"aleph_sbx_{uuid.uuid4().hex[:12]}"
        has_git = (repo_path / ".git").exists()
        wt_parent = Path(tempfile.mkdtemp(prefix="aleph_docker_wt_"))
        wt_dir = wt_parent / "workspace"
        timed_out = False
        killed = 0
        rc = 1
        stdout = ""
        stderr = ""
        cas_digest = ""

        try:
            if has_git:
                subprocess.run(
                    ["git", "-C", str(repo_path), "worktree", "add", "--detach", str(wt_dir), "HEAD"],
                    capture_output=True,
                    text=True,
                    check=True,
                    shell=False,
                )
            else:
                shutil.copytree(repo_path, wt_dir)

            if overlay_files:
                for rel, content in overlay_files.items():
                    fp = (wt_dir / rel).resolve()
                    if wt_dir.resolve() not in fp.parents and fp != wt_dir.resolve():
                        raise ValueError(f"Path traversal blocked in overlay: {rel}")
                    fp.parent.mkdir(parents=True, exist_ok=True)
                    fp.write_text(content, encoding="utf-8")

            docker_cmd = self.build_docker_command(container_name, wt_dir, command, env_allowlist=env_allowlist)
            try:
                proc = subprocess.run(docker_cmd, capture_output=True, text=True, timeout=timeout_sec, shell=False)
                rc = proc.returncode
                stdout = proc.stdout or ""
                stderr = proc.stderr or ""
            except subprocess.TimeoutExpired as exc:
                timed_out = True
                rc = 124
                stdout = exc.stdout.decode("utf-8", errors="ignore") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
                stderr = exc.stderr.decode("utf-8", errors="ignore") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
                self._cleanup_container(container_name)
                killed = 1
            cas_digest = _hash_workspace_cas(wt_dir)
        finally:
            self._cleanup_container(container_name)
            if has_git and wt_dir.exists():
                subprocess.run(
                    ["git", "-C", str(repo_path), "worktree", "remove", "--force", str(wt_dir)],
                    capture_output=True,
                    text=True,
                    shell=False,
                )
                subprocess.run(["git", "-C", str(repo_path), "worktree", "prune"], capture_output=True, text=True, shell=False)
            shutil.rmtree(wt_parent, ignore_errors=True)

        return SandboxResult(
            exit_code=rc,
            stdout=stdout,
            stderr=stderr,
            duration_ms=round((time.perf_counter() - t0) * 1000.0, 3),
            isolation_tier=self.isolation_tier,
            timed_out=timed_out,
            killed_processes=killed,
            artifacts_cas_sha256=cas_digest,
            command=cmd_str,
            worktree_clean=not wt_parent.exists(),
        )


class IsolatedWorktreeProcessDriver:
    """
    Driver determinista de aislamiento local basado en git worktree efímero real + entorno limpio
    (sin secretos del host) + terminación dura del árbol de subprocesos del SO al exceder timeout.
    """

    isolation_tier = "PROCESS_WORKTREE"

    @staticmethod
    def _kill_process_tree(proc: subprocess.Popen) -> int:
        if proc.poll() is not None:
            return 0
        killed = 1
        if os.name == "nt":
            try:
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
            except Exception:
                pass
            if proc.poll() is None:
                try:
                    proc.kill()
                except Exception:
                    pass
        else:
            try:
                import signal
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        return killed

    def execute(
        self,
        repo_dir: Path,
        command: Union[str, Sequence[str]],
        timeout_sec: float = 30.0,
        env_allowlist: Optional[Dict[str, str]] = None,
        overlay_files: Optional[Dict[str, str]] = None,
    ) -> SandboxResult:
        cmd_str = _format_cmd_display(command)
        t0 = time.perf_counter()
        sec = AegisShield.scan_text(cmd_str)
        if not sec.safe:
            reason = sec.findings[0].rule_id if sec.findings else "AEGIS_BLOCKED"
            return SandboxResult(
                exit_code=126,
                stdout="",
                stderr=f"Blocked by AegisShield: {reason}",
                duration_ms=round((time.perf_counter() - t0) * 1000.0, 3),
                isolation_tier=self.isolation_tier,
                timed_out=False,
                killed_processes=0,
                artifacts_cas_sha256="",
                command=cmd_str,
                worktree_clean=True,
                blocked_by_aegis=True,
                aegis_reason=reason,
            )

        repo_path = Path(repo_dir).resolve()
        has_git = (repo_path / ".git").exists()
        wt_parent = Path(tempfile.mkdtemp(prefix="aleph_proc_wt_"))
        wt_dir = wt_parent / "workspace"
        timed_out = False
        killed = 0
        rc = 1
        stdout = ""
        stderr = ""
        cas_digest = ""

        try:
            if has_git:
                git_add = subprocess.run(
                    ["git", "-C", str(repo_path), "worktree", "add", "--detach", str(wt_dir), "HEAD"],
                    capture_output=True,
                    text=True,
                )
                if git_add.returncode != 0:
                    shutil.copytree(repo_path, wt_dir, ignore=shutil.ignore_patterns(".git", "__pycache__", ".pytest_cache"))
                    has_git = False
            else:
                shutil.copytree(repo_path, wt_dir, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))

            if overlay_files:
                for rel, content in overlay_files.items():
                    fp = (wt_dir / rel).resolve()
                    if wt_dir.resolve() not in fp.parents and fp != wt_dir.resolve():
                        raise ValueError(f"Path traversal blocked in overlay: {rel}")
                    fp.parent.mkdir(parents=True, exist_ok=True)
                    fp.write_text(content, encoding="utf-8")

            clean_env = _build_isolated_env(wt_parent, env_allowlist=env_allowlist)
            popen_kwargs: Dict[str, Any] = {
                "cwd": str(wt_dir),
                "env": clean_env,
                "stdout": subprocess.PIPE,
                "stderr": subprocess.PIPE,
                "text": True,
                "shell": isinstance(command, str),
            }
            if os.name == "nt":
                popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
            else:
                popen_kwargs["start_new_session"] = True

            proc = subprocess.Popen(command, **popen_kwargs)
            try:
                stdout, stderr = proc.communicate(timeout=timeout_sec)
                rc = proc.returncode if proc.returncode is not None else 0
            except subprocess.TimeoutExpired:
                timed_out = True
                killed = self._kill_process_tree(proc)
                try:
                    stdout, stderr = proc.communicate(timeout=3)
                except Exception:
                    stdout, stderr = "", ""
                rc = 124
            cas_digest = _hash_workspace_cas(wt_dir)
        finally:
            if has_git and wt_dir.exists():
                subprocess.run(
                    ["git", "-C", str(repo_path), "worktree", "remove", "--force", str(wt_dir)],
                    capture_output=True,
                    text=True,
                )
                subprocess.run(["git", "-C", str(repo_path), "worktree", "prune"], capture_output=True, text=True)
            shutil.rmtree(wt_parent, ignore_errors=True)

        return SandboxResult(
            exit_code=rc,
            stdout=stdout or "",
            stderr=stderr or "",
            duration_ms=round((time.perf_counter() - t0) * 1000.0, 3),
            isolation_tier=self.isolation_tier,
            timed_out=timed_out,
            killed_processes=killed,
            artifacts_cas_sha256=cas_digest,
            command=cmd_str,
            worktree_clean=not wt_parent.exists(),
        )


def probe_sandbox_environment() -> Dict[str, Any]:
    docker_info = detect_docker_backend()
    docker_ok = bool(docker_info.get("available", False))
    return {
        "docker_available": docker_ok,
        "docker_backend": docker_info.get("backend", "none"),
        "wsl_distro": docker_info.get("wsl_distro"),
        "wsl_distros_detected": docker_info.get("wsl_distros_detected", []),
        "wsl_available": bool(shutil.which("wsl")),
        "git_available": bool(shutil.which("git")),
        "taskkill_available": bool(shutil.which("taskkill")),
        "default_isolation_tier": str(docker_info.get("isolation_tier", "PROCESS_WORKTREE")),
    }


def create_sandbox_driver(mode: str = "auto", **kwargs: Any) -> Union[DockerSandboxDriver, IsolatedWorktreeProcessDriver]:
    m = str(mode or "auto").strip().lower()
    if m == "docker":
        info = detect_docker_backend(auto_start_wsl_docker=True)
        if not info.get("available"):
            raise RuntimeError("Requested sandbox mode 'docker', but Docker daemon is not running")
        kwargs.setdefault("backend", info.get("backend", "native"))
        kwargs.setdefault("wsl_distro", info.get("wsl_distro"))
        kwargs.setdefault("wsl_use_root", bool(info.get("wsl_use_root", False)))
        return DockerSandboxDriver(**kwargs)
    if m == "auto":
        info = detect_docker_backend(auto_start_wsl_docker=True)
        if info.get("available"):
            kwargs.setdefault("backend", info.get("backend", "native"))
            kwargs.setdefault("wsl_distro", info.get("wsl_distro"))
            kwargs.setdefault("wsl_use_root", bool(info.get("wsl_use_root", False)))
            return DockerSandboxDriver(**kwargs)
    return IsolatedWorktreeProcessDriver()
