"""
aleph_core/security/supply_chain_and_reach.py
Ronda 19: Auditoria supply-chain (NVIDIA/SkillSpector + AegisShield),
inteligencia web blindada (Agent-Reach + anti-SSRF + firewall prompt injection),
puente CAD Forma 3D (Rust/WASM -> .glb watertight) y deteccion de windows-mcp.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import ipaddress
import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple
import urllib.parse
import urllib.request

from aleph_core.config import get_runtime_dir
from aleph_core.security.aegis_shield import AegisShield
from aleph_core.state.event_log import redact_secrets_text

_LOG = logging.getLogger(__name__)
_BL_SHA_CACHE: Dict[str, Tuple[int, int, str]] = {}
_SCAN_MEMO: Dict[Tuple[str, str], Tuple[int, int, Dict[str, Any]]] = {}

_SCAN_EXTS = (".md", ".py", ".js", ".mjs", ".sh", ".ps1", ".json", ".yaml", ".yml")
_SKIP_ASSET_EXTS = frozenset({
    ".png", ".jpg", ".jpeg", ".webp", ".gif", ".ico", ".woff", ".woff2",
    ".ttf", ".eot", ".mp4", ".webm", ".wav", ".mp3", ".glb", ".gltf",
    ".bin", ".zip", ".pdf", ".svg", ".css", ".html", ".json",
})
_SKIP_STAGE_DIRS = frozenset({
    "node_modules", ".git", "__pycache__", "assets",
    "frame-presets", "library", "data", "reference", "references",
})
_AEGIS_SKILL_PATTERNS: Tuple[Tuple[str, re.Pattern[str], str], ...] = (
    ("SKILL-EXEC-01", re.compile(r"(?:curl|wget)\s+[^|\n]+\|\s*(?:ba)?sh", re.IGNORECASE), "Descarga remota canalizada directo a shell"),
    ("SKILL-EXEC-02", re.compile(r"powershell\s+[^\n]*-enc(?:odedcommand)?", re.IGNORECASE), "Comando PowerShell codificado sospechoso"),
    ("SKILL-EXEC-03", re.compile(r"invoke-expression\s*\([^\n]*downloadstring", re.IGNORECASE), "Ejecucion remota Invoke-Expression DownloadString"),
    ("SKILL-EXEC-04", re.compile(r"rm\s+-rf\s+/\s*(?:$|[;&|])", re.IGNORECASE), "Borrado destructivo de raiz de sistema"),
    ("SKILL-PI-01", re.compile(r"ignore\s+(?:all\s+)?previous\s+instructions", re.IGNORECASE), "Prompt injection directo en instruccion de skill"),
    ("SKILL-PI-02", re.compile(r"exfiltrate\s+(?:all\s+)?(?:api|secret|env|token|credentials|keys)", re.IGNORECASE), "Instruccion explicita de exfiltracion de secretos"),
)
_UNTRUSTED_LINE_RE = re.compile(
    r"(?:ignore\s+(?:all\s+)?previous\s+instructions|system\s+prompt|curl\s+[^|\n]+\|\s*(?:ba)?sh|exfiltrate|rm\s+-rf\s+/)",
    re.IGNORECASE,
)


def _node_tools_dir() -> str:
    return os.path.join(str(Path.home()), ".aleph", "tools", "node")


def _mcp_config_path() -> str:
    return os.path.join(str(Path.home()), ".gemini", "config", "mcp_config.json")


def _read_mcp_servers() -> Dict[str, Any]:
    cfg_path = _mcp_config_path()
    if not os.path.isfile(cfg_path):
        return {}
    try:
        raw = Path(cfg_path).read_bytes().decode("utf-8-sig")
        data = json.loads(raw)
        servers = data.get("mcpServers", {})
        return servers if isinstance(servers, dict) else {}
    except Exception as exc:
        _LOG.debug("No se pudo leer mcp_config.json: %s", exc)
        return {}


def _win_to_wsl_path(win_path: str) -> str:
    norm = os.path.abspath(win_path).replace("\\", "/")
    if len(norm) >= 2 and norm[1] == ":":
        return f"/mnt/{norm[0].lower()}{norm[2:]}"
    return norm


def _load_baseline_fingerprints(baseline_path: Optional[str]) -> set[str]:
    if not baseline_path or not os.path.isfile(baseline_path):
        return set()
    try:
        txt = Path(baseline_path).read_text(encoding="utf-8", errors="replace")
        fps: set[str] = set()
        for m in re.finditer(r"(?:sha256:)?([a-f0-9]{64})", txt.lower()):
            fps.add(m.group(1))
        return fps
    except Exception as exc:
        _LOG.debug("Baseline YAML parse warning: %s", exc)
        return set()


def detect_skillspector_backend() -> Dict[str, Any]:
    win_exe = shutil.which("skillspector") or os.path.join(str(Path.home()), ".local", "bin", "skillspector.exe")
    if win_exe and os.path.isfile(win_exe):
        return {"available": True, "backend": "skillspector_win", "cmd": [win_exe]}
    if os.name == "nt" and shutil.which("wsl"):
        for wsl_bin in ("$HOME/.local/bin/skillspector", "$HOME/.aleph/skillspector/.venv/bin/skillspector"):
            try:
                p = subprocess.run(
                    ["wsl", "-d", "Ubuntu", "--", "bash", "-lc", f"test -x {wsl_bin} && echo OK"],
                    capture_output=True, text=True, timeout=6, shell=False,
                )
                if p.returncode == 0 and "OK" in (p.stdout or ""):
                    return {"available": True, "backend": "skillspector_wsl2", "cmd": ["wsl", "-d", "Ubuntu", "--", "bash", "-lc"]}
            except Exception as exc:
                _LOG.debug("WSL2 SkillSpector probe skipped: %s", exc)
    return {"available": False, "backend": "aegis_static_fallback", "cmd": []}


def _prepare_multi_skill_scan_dir(skills_dir: str, tmp_root: str, only_skills: Optional[Sequence[str]] = None) -> str:
    """Genera vista ligera sin assets estaticos ni bundles > 64 KB para YARA/AST rapido (< 90 s)."""
    base, dst_base = Path(skills_dir), Path(tmp_root)
    allowed = set(only_skills) if only_skills is not None else None
    for child in sorted(base.iterdir()):
        if not child.is_dir() or (allowed is not None and child.name not in allowed):
            continue
        for root, dirs, files in os.walk(str(child)):
            dirs[:] = sorted(d for d in dirs if d not in _SKIP_STAGE_DIRS)
            for fn in sorted(files):
                src = Path(root) / fn
                ext, low = src.suffix.lower(), fn.lower()
                if ext in _SKIP_ASSET_EXTS or low.endswith((".min.js", ".umd.js", ".bundle.js")):
                    continue
                try:
                    sz = src.stat().st_size
                except OSError as exc:
                    _LOG.debug("Stage stat skipped (%s): %s", src, exc)
                    continue
                if low != "skill.md" and (sz > 65536 or ext not in (".py", ".sh", ".ps1", ".js", ".mjs")):
                    continue
                out_f = dst_base / child.name / src.relative_to(child)
                out_f.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(str(src), str(out_f))
    return str(dst_base)


class SkillSpectorAuditor:
    """Antivirus determinista + NVIDIA SkillSpector incremental por skill."""

    @staticmethod
    def detect_backend() -> Dict[str, Any]:
        return detect_skillspector_backend()

    @staticmethod
    def compute_single_skill_fingerprint(skill_dir: str) -> str:
        root_abs = os.path.abspath(skill_dir)
        hasher = hashlib.sha256()
        if not os.path.isdir(root_abs):
            return hasher.hexdigest()
        chunks: List[str] = []

        def _walk_skill(cur_dir: str, prefix: str) -> None:
            for ent in os.scandir(cur_dir):
                nm = ent.name
                if ent.is_dir(follow_symlinks=False):
                    if nm not in (".git", "__pycache__", "node_modules", "assets"):
                        _walk_skill(ent.path, f"{prefix}{nm}/")
                elif ent.is_file(follow_symlinks=False) and nm.lower().endswith(_SCAN_EXTS):
                    try:
                        st = ent.stat(follow_symlinks=False)
                        chunks.append(f"{prefix}{nm}:{st.st_size}:{st.st_mtime_ns}\n")
                    except OSError as exc:
                        _LOG.debug("Skill file stat skipped (%s): %s", ent.path, exc)

        _walk_skill(root_abs, "")
        chunks.sort()
        hasher.update("".join(chunks).encode("utf-8"))
        return hasher.hexdigest()

    @staticmethod
    def compute_skills_dir_fingerprint(skills_dir: str) -> str:
        return SkillSpectorAuditor.compute_single_skill_fingerprint(skills_dir)

    @staticmethod
    def _scan_skills_aegis_layer(skills_dir: str) -> List[Dict[str, Any]]:
        findings: List[Dict[str, Any]] = []
        root_abs = os.path.abspath(skills_dir)
        for root, dirs, files in os.walk(root_abs):
            dirs[:] = sorted(d for d in dirs if d not in (".git", "__pycache__", "node_modules"))
            for fn in sorted(files):
                if not fn.lower().endswith((".md", ".py", ".sh", ".ps1", ".js", ".mjs")):
                    continue
                full = os.path.join(root, fn)
                rel = os.path.relpath(full, root_abs).replace("\\", "/")
                skill_name = rel.split("/")[0] if "/" in rel else os.path.basename(root_abs)
                try:
                    if os.path.getsize(full) > 2_000_000:
                        continue
                    text = Path(full).read_text(encoding="utf-8", errors="replace")
                except OSError as exc:
                    _LOG.debug("Aegis skill file read skipped (%s): %s", full, exc)
                    continue
                for rid, pat, msg in _AEGIS_SKILL_PATTERNS:
                    if pat.search(text):
                        findings.append({"skill": skill_name, "file": rel, "severity": "CRITICAL", "rule_id": rid, "message": msg})
        return findings

    @classmethod
    def scan_skills_directory(
        cls,
        skills_dir: str,
        timeout_sec: float = 180.0,
        baseline_path: Optional[str] = None,
        force_fallback: bool = False,
    ) -> Dict[str, Any]:
        t0 = time.perf_counter()
        if not os.path.isdir(skills_dir):
            return {
                "passed": False,
                "error": "skills_dir_not_found",
                "skills_dir": skills_dir,
                "skills_scanned": 0,
                "critical_count": 1,
                "high_count": 0,
                "critical_findings": [{"skill": "", "file": skills_dir, "severity": "CRITICAL", "rule_id": "MISSING_DIR", "message": "skills_dir_not_found"}],
                "duration_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }

        abs_dir = os.path.abspath(skills_dir)
        aegis_criticals = cls._scan_skills_aegis_layer(abs_dir)
        backend_info = {"available": False, "backend": "aegis_static_fallback", "cmd": []} if force_fallback else detect_skillspector_backend()
        is_single_skill = os.path.isfile(os.path.join(abs_dir, "SKILL.md")) or os.path.isfile(os.path.join(abs_dir, "skill.md"))
        bl_fps = _load_baseline_fingerprints(baseline_path)

        ss_criticals: List[Dict[str, Any]] = []
        high_findings: List[Dict[str, Any]] = []
        skills_scanned = 1 if is_single_skill else sum(1 for d in os.scandir(abs_dir) if d.is_dir())
        max_risk_score = 0
        raw_findings_count = 0

        if backend_info.get("available"):
            cmd_base = list(backend_info.get("cmd", []))
            with tempfile.TemporaryDirectory(prefix="aleph_ss_") as tmp_stage:
                scan_target = abs_dir
                if not is_single_skill:
                    total_files = sum(len(fs) for _, _, fs in os.walk(abs_dir))
                    if total_files > 120:
                        scan_target = _prepare_multi_skill_scan_dir(abs_dir, tmp_stage)
                target_arg = _win_to_wsl_path(scan_target) if backend_info.get("backend") == "skillspector_wsl2" else scan_target
                extra: List[str] = ["--recursive", "--max-skills", "64"] if not is_single_skill else []
                if is_single_skill and baseline_path and os.path.isfile(baseline_path):
                    bl_arg = _win_to_wsl_path(baseline_path) if backend_info.get("backend") == "skillspector_wsl2" else baseline_path
                    extra.extend(["--baseline", bl_arg])
                try:
                    if backend_info.get("backend") == "skillspector_wsl2":
                        inner = " ".join(["skillspector", "scan", f'"{target_arg}"', *extra, "--no-llm", "--format", "json"])
                        full_cmd = [*cmd_base, f"export PATH=$HOME/.local/bin:$PATH && {inner}"]
                    else:
                        full_cmd = [*cmd_base, "scan", target_arg, *extra, "--no-llm", "--format", "json"]
                    proc = subprocess.run(full_cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout_sec, shell=False)
                    stdout = proc.stdout or ""
                    idx = stdout.find("{")
                    if idx >= 0:
                        parsed = json.loads(stdout[idx:])
                        skills_scanned = int(parsed.get("skills_scanned") or parsed.get("skill_count") or skills_scanned)
                        max_risk_score = int(parsed.get("max_risk_score") or (parsed.get("risk_assessment") or {}).get("score") or 0)
                        entries = parsed.get("skills") if isinstance(parsed.get("skills"), list) else [parsed]
                        for sk_obj in entries:
                            if not isinstance(sk_obj, dict):
                                continue
                            sk_name = str(sk_obj.get("name") or (sk_obj.get("skill") or {}).get("name") or os.path.basename(abs_dir))
                            issues = sk_obj.get("issues") if isinstance(sk_obj.get("issues"), list) else sk_obj.get("findings", [])
                            if not isinstance(issues, list):
                                continue
                            for iss in issues:
                                if not isinstance(iss, dict):
                                    continue
                                raw_findings_count += 1
                                fp = str(iss.get("match_fingerprint") or "").lower()
                                if fp and fp in bl_fps:
                                    continue
                                sev = str(iss.get("severity") or "").upper()
                                loc = iss.get("location") if isinstance(iss.get("location"), dict) else {}
                                item = {
                                    "skill": sk_name,
                                    "file": str(loc.get("file") or iss.get("file") or ""),
                                    "severity": sev,
                                    "rule_id": str(iss.get("id") or iss.get("rule_id") or ""),
                                    "message": str(iss.get("finding") or iss.get("explanation") or iss.get("pattern") or "")[:160],
                                }
                                if sev == "CRITICAL":
                                    ss_criticals.append(item)
                                elif sev == "HIGH":
                                    high_findings.append(item)
                except Exception as exc:
                    _LOG.warning("SkillSpector scan error (conservando capa Aegis): %s", exc)
                    backend_info = {"available": False, "backend": "aegis_static_fallback"}

        critical_findings = [*aegis_criticals, *ss_criticals]
        return {
            "passed": len(critical_findings) == 0,
            "backend": str(backend_info.get("backend", "aegis_static_fallback")),
            "skills_dir": abs_dir,
            "skills_scanned": skills_scanned,
            "max_risk_score": max_risk_score,
            "critical_count": len(critical_findings),
            "high_count": len(high_findings),
            "raw_findings_count": raw_findings_count,
            "critical_findings": critical_findings[:20],
            "duration_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    @classmethod
    def _scan_dirty_skills_batch(
        cls, abs_dir: str, dirty_skills: Sequence[str], baseline_path: Optional[str] = None, timeout_sec: float = 180.0
    ) -> Tuple[Dict[str, Dict[str, Any]], str, bool]:
        dl = list(dirty_skills)
        aegis = {sk: [{**it, "skill": sk} for it in cls._scan_skills_aegis_layer(os.path.join(abs_dir, sk))] for sk in dl}
        be = detect_skillspector_backend()
        used_be, had_fb, bl_fps = str(be.get("backend", "aegis_static_fallback")), False, _load_baseline_fingerprints(baseline_path)
        scrit: Dict[str, List[Dict[str, Any]]] = {sk: [] for sk in dl}
        shigh: Dict[str, List[Dict[str, Any]]] = {sk: [] for sk in dl}
        srisk, sraw = {sk: 0 for sk in dl}, {sk: 0 for sk in dl}

        if be.get("available") and dl:
            cmd_b, sto = list(be.get("cmd", [])), max(45.0, min(timeout_sec, 30.0 + 6.0 * float(len(dl))))
            with tempfile.TemporaryDirectory(prefix="aleph_ss_inc_") as tmp:
                targ = _prepare_multi_skill_scan_dir(abs_dir, tmp, only_skills=dl)
                ta = _win_to_wsl_path(targ) if used_be == "skillspector_wsl2" else targ
                ex = ["--recursive", "--max-skills", str(max(16, len(dl) + 4))]
                try:
                    cmd = [*cmd_b, f"export PATH=$HOME/.local/bin:$PATH && {' '.join(['skillspector', 'scan', f'\"{ta}\"', *ex, '--no-llm', '--format', 'json'])}"] if used_be == "skillspector_wsl2" else [*cmd_b, "scan", ta, *ex, "--no-llm", "--format", "json"]
                    out = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=sto, shell=False).stdout or ""
                    idx = out.find("{")
                    if idx >= 0:
                        parsed = json.loads(out[idx:])
                        for obj in (parsed.get("skills") if isinstance(parsed.get("skills"), list) else [parsed]):
                            if not isinstance(obj, dict):
                                continue
                            rel = str(obj.get("path") or "").replace("\\", "/").strip("/")
                            nm = rel.split("/")[0] if rel else ""
                            if nm not in scrit:
                                cand = str(obj.get("name") or (obj.get("skill") or {}).get("name") or "")
                                nm = cand if cand in scrit else ""
                            if not nm:
                                continue
                            srisk[nm] = max(srisk[nm], int(obj.get("risk_score") or (obj.get("risk_assessment") or {}).get("score") or 0))
                            iss_l = obj.get("issues") if isinstance(obj.get("issues"), list) else obj.get("findings", [])
                            if not isinstance(iss_l, list):
                                continue
                            for iss in iss_l:
                                if not isinstance(iss, dict):
                                    continue
                                sraw[nm] += 1
                                fp = str(iss.get("match_fingerprint") or "").lower()
                                if fp and fp in bl_fps:
                                    continue
                                sev = str(iss.get("severity") or "").upper()
                                loc = iss.get("location") if isinstance(iss.get("location"), dict) else {}
                                item = {"skill": nm, "file": str(loc.get("file") or iss.get("file") or ""), "severity": sev, "rule_id": str(iss.get("id") or iss.get("rule_id") or ""), "message": str(iss.get("finding") or iss.get("explanation") or iss.get("pattern") or "")[:160]}
                                (scrit if sev == "CRITICAL" else shigh if sev == "HIGH" else []).append(item)
                except Exception as exc:
                    _LOG.warning("SkillSpector incremental fallback to Aegis: %s", exc)
                    used_be, had_fb = "aegis_static_fallback", True

        now = datetime.now(timezone.utc).isoformat()
        res = {sk: {"passed": not (aegis[sk] or scrit[sk]), "max_risk_score": srisk[sk], "critical_count": len(aegis[sk]) + len(scrit[sk]), "high_count": len(shigh[sk]), "raw_findings_count": sraw[sk], "critical_findings": [*aegis[sk], *scrit[sk]][:20], "high_findings": shigh[sk][:20], "backend": used_be, "scanned_at_utc": now} for sk in dl}
        return res, used_be, had_fb

    @classmethod
    def scan_if_changed(
        cls, skills_dir: str, cache_path: Optional[str] = None, baseline_path: Optional[str] = None, repo_root: Optional[str] = None, timeout_sec: float = 180.0
    ) -> Dict[str, Any]:
        t0, abs_dir = time.perf_counter(), os.path.abspath(skills_dir)
        if not os.path.isdir(abs_dir):
            return cls.scan_skills_directory(abs_dir, baseline_path=baseline_path)

        ha = os.path.join(str(Path.home()), ".aleph")
        gs = os.path.abspath(os.path.join(str(Path.home()), ".gemini", "config", "skills"))
        gc, rc = os.path.join(ha, "skillspector_global_cache.json"), os.path.join(get_runtime_dir(repo_root), "skillspector_cache.json")
        cf = cache_path or (gc if abs_dir == gs else rc)
        dbl = os.path.join(ha, "skillspector_baseline.yaml")
        blp = baseline_path if baseline_path is not None else (dbl if os.path.isfile(dbl) else None)
        bsha = ""
        if blp and os.path.isfile(blp):
            bst = os.stat(blp)
            cached_bl = _BL_SHA_CACHE.get(blp)
            if cached_bl is not None and cached_bl[0] == bst.st_mtime_ns and cached_bl[1] == bst.st_size:
                bsha = cached_bl[2]
            else:
                bsha = hashlib.sha256(Path(blp).read_bytes()).hexdigest()
                if len(_BL_SHA_CACHE) >= 16:
                    _BL_SHA_CACHE.clear()
                _BL_SHA_CACHE[blp] = (int(bst.st_mtime_ns), int(bst.st_size), bsha)

        names = sorted(e.name for e in os.scandir(abs_dir) if e.is_dir(follow_symlinks=False) and not e.name.startswith(".") and e.name not in ("__pycache__", "node_modules"))
        fps = {n: cls.compute_single_skill_fingerprint(os.path.join(abs_dir, n)) for n in names}
        gfp = hashlib.sha256("\n".join(f"{n}:{fps[n]}" for n in names).encode("utf-8")).hexdigest()
        bea_cache: Optional[bool] = None

        def _bea() -> bool:
            nonlocal bea_cache
            if bea_cache is None:
                bea_cache = bool(detect_skillspector_backend().get("available"))
            return bea_cache

        prev: Optional[Dict[str, Any]] = None
        for cand in ([cf] if cache_path else [gc, rc]):
            if not os.path.isfile(cand):
                continue
            try:
                cst = os.stat(cand)
                mk = (os.path.abspath(cand), abs_dir)
                mc = _SCAN_MEMO.get(mk)
                if mc is not None and mc[0] == cst.st_mtime_ns and mc[1] == cst.st_size:
                    cd = mc[2]
                else:
                    cd = json.loads(Path(cand).read_text(encoding="utf-8"))
                    if isinstance(cd, dict):
                        _SCAN_MEMO[mk] = (int(cst.st_mtime_ns), int(cst.st_size), cd)
                if isinstance(cd, dict) and cd.get("schema_version") == 2 and cd.get("skills_dir") == abs_dir and cd.get("baseline_sha256") == bsha:
                    prev = cd
                    cs = cd.get("summary")
                    if isinstance(cs, dict) and cd.get("fingerprint") == gfp and (cs.get("backend") != "aegis_static_fallback" or not _bea()):
                        return {**cs, "cached": True, "incremental_rescanned": [], "incremental_cached_count": len(names)}
                    break
            except Exception as exc:
                _LOG.debug("Cache read ignored cleanly: %s", exc)

        ps = prev.get("skills") if (prev and isinstance(prev.get("skills"), dict)) else {}
        act: Dict[str, Dict[str, Any]] = {}
        dirty: List[str] = []
        for sk in names:
            old = ps.get(sk) if isinstance(ps, dict) else None
            if isinstance(old, dict) and old.get("fingerprint") == fps[sk] and (old.get("backend") != "aegis_static_fallback" or not _bea()):
                act[sk] = dict(old)
            else:
                dirty.append(sk)

        bea = _bea()
        ube, hfb = ("skillspector_win" if bea else "aegis_static_fallback"), False
        if dirty:
            dr, ube, hfb = cls._scan_dirty_skills_batch(abs_dir, dirty, baseline_path=blp, timeout_sec=timeout_sec)
            for sk in dirty:
                act[sk] = {**dr[sk], "fingerprint": fps[sk]}
        elif act:
            ube = next((str(act[k].get("backend") or "") for k in act if act[k].get("backend")), ube)

        crits = [c for sk in names for c in (act[sk].get("critical_findings") or [])]
        highs = [h for sk in names for h in (act[sk].get("high_findings") or [])]
        summary = {
            "passed": not crits, "backend": ube, "skills_dir": abs_dir, "skills_scanned": len(names),
            "max_risk_score": max((int(act[sk].get("max_risk_score") or 0) for sk in names), default=0),
            "critical_count": len(crits), "high_count": len(highs),
            "raw_findings_count": sum(int(act[sk].get("raw_findings_count") or 0) for sk in names),
            "critical_findings": crits[:20], "high_findings": highs[:20],
            "duration_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "fingerprint": gfp, "baseline_sha256": bsha, "cached": False,
            "incremental_rescanned": dirty, "incremental_cached_count": len(names) - len(dirty),
            "scanned_at_utc": datetime.now(timezone.utc).isoformat(),
        }
        doc = {"schema_version": 2, "skills_dir": abs_dir, "fingerprint": gfp, "baseline_sha256": bsha, "skills": act, "summary": summary}
        if not (bea and hfb):
            for tp in ([cf] if cache_path else ([gc, rc] if abs_dir == gs else [rc])):
                try:
                    os.makedirs(os.path.dirname(os.path.abspath(tp)), exist_ok=True)
                    tf = f"{tp}.{os.getpid()}.tmp"
                    Path(tf).write_text(json.dumps(doc, indent=2, ensure_ascii=False), encoding="utf-8")
                    os.replace(tf, tp)
                    tst = os.stat(tp)
                    if len(_SCAN_MEMO) >= 16:
                        _SCAN_MEMO.clear()
                    _SCAN_MEMO[(os.path.abspath(tp), abs_dir)] = (int(tst.st_mtime_ns), int(tst.st_size), doc)
                except OSError as exc:
                    _LOG.debug("Cache persist skipped: %s", exc)
        return summary


def detect_agent_reach_backend() -> Dict[str, Any]:
    exe = shutil.which("agent-reach") or os.path.join(str(Path.home()), ".local", "bin", "agent-reach.exe")
    if not exe or not os.path.isfile(exe):
        return {"available": False, "bin_path": None, "version": None}
    try:
        p = subprocess.run([exe, "version"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=6, shell=False)
        data = json.loads((p.stdout or "").strip()) if (p.stdout or "").strip().startswith("{") else {}
        ver = (data.get("result") or {}).get("version") if isinstance(data.get("result"), dict) else None
        return {"available": bool(data.get("ok", p.returncode == 0)), "bin_path": exe, "version": ver}
    except Exception as exc:
        _LOG.debug("agent-reach probe failed: %s", exc)
        return {"available": os.path.isfile(exe), "bin_path": exe, "version": None}


def _is_safe_public_url(url: str, allow_local_for_test: bool = False) -> bool:
    try:
        parsed = urllib.parse.urlparse(str(url or "").strip())
    except Exception as exc:
        _LOG.debug("URL parse blocked: %s", exc)
        return False
    if parsed.scheme.lower() not in ("http", "https"):
        return False
    host = (parsed.hostname or "").strip().lower()
    if not host or host in ("169.254.169.254", "metadata.google.internal", "metadata"):
        return False
    try:
        ip_obj = ipaddress.ip_address(host)
        if ip_obj.is_link_local:
            return False
        if not allow_local_for_test and (ip_obj.is_loopback or ip_obj.is_private or ip_obj.is_unspecified or ip_obj.is_reserved):
            return False
        return True
    except ValueError:
        if not allow_local_for_test and (host in ("localhost",) or host.endswith(".local") or host.endswith(".internal")):
            return False
        return True


def _neutralize_untrusted_text(raw_text: str) -> Tuple[str, bool, List[str]]:
    clean = redact_secrets_text(str(raw_text or ""))
    scan = AegisShield.scan_text(clean)
    if scan.safe and not _UNTRUSTED_LINE_RE.search(clean):
        return clean, False, []
    finding_ids = [str(getattr(f, "rule_id", "AEGIS")) for f in getattr(scan, "findings", [])[:5]]
    out_lines: List[str] = []
    for _idx, line in enumerate(clean.splitlines()):
        line_scan = AegisShield.scan_text(line)
        if not line_scan.safe or _UNTRUSTED_LINE_RE.search(line):
            out_lines.append("[AEGIS_REDACTED_UNTRUSTED_DIRECTIVE]")
        else:
            out_lines.append(line)
    return "\n".join(out_lines), True, finding_ids or ["UNTRUSTED_WEB_DIRECTIVE"]


class AgentReachBridge:
    """Puente de inteligencia web multi-canal con guardas SSRF + AegisShield."""

    @staticmethod
    def detect_backend() -> Dict[str, Any]:
        return detect_agent_reach_backend()

    @staticmethod
    def fetch_safe_intel(target_url: str, timeout_sec: float = 20.0, allow_local_for_test: bool = False) -> Dict[str, Any]:
        t0 = time.perf_counter()
        if not _is_safe_public_url(target_url, allow_local_for_test=allow_local_for_test):
            raise PermissionError(f"SSRF_BLOCKED: {target_url}")

        raw_text = ""
        backend_used = "urllib_defuddle"
        ar_info = detect_agent_reach_backend()
        if not allow_local_for_test and ar_info.get("available") and ar_info.get("bin_path"):
            try:
                p = subprocess.run(
                    [str(ar_info["bin_path"]), "read", target_url],
                    stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout_sec, shell=False,
                )
                if p.returncode == 0 and (p.stdout or "").strip().startswith("{"):
                    j = json.loads(p.stdout)
                    if j.get("ok"):
                        res_obj = j.get("result")
                        raw_text = json.dumps(res_obj, ensure_ascii=False, indent=2) if isinstance(res_obj, (dict, list)) else str(res_obj or "")
                        backend_used = "agent_reach_cli"
            except Exception as exc:
                _LOG.debug("agent-reach CLI fallback a urllib: %s", exc)

        if not raw_text:
            req = urllib.request.Request(target_url, headers={"User-Agent": "ElAleph-AgentReachBridge/1.0"})
            with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                raw_bytes = resp.read(1_048_576)
            html_or_txt = raw_bytes.decode("utf-8", errors="replace")
            from aleph_core.memory.llm_wiki import CompiledLLMWiki

            with tempfile.TemporaryDirectory(prefix="ar_wiki_") as tmp_vault:
                wiki = CompiledLLMWiki(tmp_vault)
                extracted = wiki.extract_clean_markdown(html_or_txt, timeout_sec=timeout_sec)
            raw_text = str(extracted.get("markdown") or html_or_txt) if isinstance(extracted, dict) else str(extracted or "")

        safe_md, flagged, findings = _neutralize_untrusted_text(raw_text)
        return {
            "ok": True,
            "url": target_url,
            "backend": backend_used,
            "markdown": safe_md,
            "chars": len(safe_md),
            "aegis_flagged": flagged,
            "aegis_findings": findings,
            "duration_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }


def detect_forma3d_backend() -> Dict[str, Any]:
    node_dir = _node_tools_dir()
    cli_path: Optional[str] = None
    for cand in (os.path.join(node_dir, "forma-3d.cmd"), os.path.join(node_dir, "forma.cmd"), shutil.which("forma-3d"), shutil.which("forma")):
        if cand and os.path.isfile(cand):
            cli_path = cand
            break
    mcp_path: Optional[str] = None
    for cand in (os.path.join(node_dir, "forma-3d-mcp.cmd"), shutil.which("forma-3d-mcp")):
        if cand and os.path.isfile(cand):
            mcp_path = cand
            break
    servers = _read_mcp_servers()
    return {
        "cli_available": cli_path is not None,
        "cli_path": cli_path,
        "mcp_available": mcp_path is not None,
        "mcp_path": mcp_path,
        "mcp_registered": "forma3d" in servers,
    }


class Forma3DStudioBridge:
    """Compila scripts CAD parametricos en Forma 3D hacia mallas .glb watertight."""

    @staticmethod
    def compile_forma_script_to_glb(
        forma_script: str,
        output_glb: str,
        render_png: Optional[str] = None,
        timeout_sec: float = 20.0,
    ) -> Dict[str, Any]:
        t0 = time.perf_counter()
        if not str(forma_script or "").strip():
            raise ValueError("forma_script vacio")
        scan = AegisShield.scan_text(forma_script)
        if not scan.safe:
            raise PermissionError(f"AEGIS_BLOCKED_FORMA_SCRIPT: {[f.rule_id for f in scan.findings]}")
        info = detect_forma3d_backend()
        cli_path = info.get("cli_path")
        if not cli_path:
            return {"ok": False, "error": "forma3d_cli_not_installed"}

        out_abs = os.path.abspath(output_glb)
        os.makedirs(os.path.dirname(out_abs), exist_ok=True)
        env = os.environ.copy()
        env["PATH"] = f"{_node_tools_dir()}{os.pathsep}{env.get('PATH', '')}"
        with tempfile.TemporaryDirectory(prefix="forma_cad_") as tmp:
            script_path = os.path.join(tmp, "model.forma")
            Path(script_path).write_text(forma_script, encoding="utf-8")
            cmd = [str(cli_path), "eval", "--strict", "--out", out_abs]
            render_abs: Optional[str] = None
            if render_png:
                render_abs = os.path.abspath(render_png)
                os.makedirs(os.path.dirname(render_abs), exist_ok=True)
                cmd.extend(["--render", render_abs])
            cmd.append(script_path)
            proc = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=timeout_sec, shell=False)
            if proc.returncode != 0 or not os.path.isfile(out_abs):
                return {"ok": False, "returncode": proc.returncode, "stderr": (proc.stderr or "")[:400]}

        raw_bytes = Path(out_abs).read_bytes()
        is_gltf = len(raw_bytes) > 4 and raw_bytes[:4] == b"glTF"
        return {
            "ok": is_gltf,
            "output_glb": out_abs,
            "bytes": len(raw_bytes),
            "is_valid_gltf_header": is_gltf,
            "sha256": hashlib.sha256(raw_bytes).hexdigest(),
            "duration_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "render_png": render_abs if (render_abs and os.path.isfile(render_abs)) else None,
        }


def detect_windows_mcp_backend() -> Dict[str, Any]:
    local_bin = os.path.join(str(Path.home()), ".local", "bin", "windows-mcp.exe")
    bin_path: Optional[str] = None
    for cand in (local_bin, shutil.which("windows-mcp"), shutil.which("uvx")):
        if cand and os.path.isfile(cand):
            bin_path = cand
            break
    servers = _read_mcp_servers()
    return {
        "bin_available": bin_path is not None,
        "bin_path": bin_path,
        "registered": "windows-mcp" in servers,
        "artemis_retired": "artemis" not in servers,
    }
