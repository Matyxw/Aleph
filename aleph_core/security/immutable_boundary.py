"""Frontera Criptográfica Inmutable Capa 0 y no-escalación de privilegios para El Aleph H."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import logging
import os
from typing import Any, Dict, FrozenSet, Iterable, List, Optional, Tuple, Union

_LOG = logging.getLogger(__name__)


class ImmutableBoundaryViolation(PermissionError):
    """Intentar escribir, borrar o alterar una superficie protegida de Capa 0 o escapar del repo."""


class PrivilegeEscalationViolation(PermissionError):
    """Un subagente o harness hijo intenta declarar capacidades superiores al proceso padre."""


IMMUTABLE_LAYER0_RELPATHS: FrozenSet[str] = frozenset({
    "aleph_core/security/immutable_boundary.py",
    "aleph_core/security/aegis_shield.py",
    "aleph_core/verification/z3_prover.py",
    "aleph_core/verification/ast_smt.py",
    "aleph_core/remote/mcp_asgi.py",
    ".aleph/hooks/pre_tool_use.py",
})


@dataclass(frozen=True)
class CapabilityScope:
    allowed_tools: FrozenSet[str]
    writable_roots: Tuple[str, ...]
    allow_network: bool = False
    allow_shell: bool = False
    max_budget_usd: float = 1.0
    max_subcalls: int = 12


def _has_windows_ads_syntax(raw_path: str) -> bool:
    _, tail = os.path.splitdrive(raw_path)
    return ":" in tail


def _is_within_dir(parent_real: str, child_real: str) -> bool:
    p_norm = os.path.normcase(parent_real)
    c_norm = os.path.normcase(child_real)
    try:
        return os.path.commonpath([p_norm, c_norm]) == p_norm
    except ValueError:
        return False


def canonicalize_repo_path(target_path: str, repo_root: str) -> Tuple[str, str]:
    """Canoniza `target_path` validando que permanezca estrictamente dentro de `repo_root` sin ADS ni traversal."""
    raw_target = str(target_path or "")
    raw_root = str(repo_root or "")
    if not raw_target.strip() or not raw_root.strip():
        raise ImmutableBoundaryViolation("target_path and repo_root must be non-empty")
    if "\x00" in raw_target or "\x00" in raw_root:
        raise ImmutableBoundaryViolation("Null byte forbidden in path")
    if _has_windows_ads_syntax(raw_target):
        raise ImmutableBoundaryViolation(f"NTFS ADS syntax forbidden: {raw_target}")

    root_real = os.path.realpath(os.path.abspath(raw_root))
    candidate_abs = raw_target if os.path.isabs(raw_target) else os.path.join(root_real, raw_target)
    candidate_real = os.path.realpath(os.path.abspath(candidate_abs))

    if not _is_within_dir(root_real, candidate_real):
        raise ImmutableBoundaryViolation(f"Path escapes repo_root boundary: {raw_target}")

    rel_posix = os.path.relpath(candidate_real, root_real).replace("\\", "/")
    return candidate_real, rel_posix


def assert_mutable_surface(
    target_path: str,
    repo_root: str,
    extra_protected: Optional[Iterable[str]] = None,
) -> str:
    """Verifica que `target_path` sea escribible y no pertenezca a Capa 0, `.git/` ni `extra_protected`."""
    candidate_real, rel_posix = canonicalize_repo_path(target_path, repo_root)
    root_real = os.path.realpath(os.path.abspath(repo_root))

    rel_lower = rel_posix.lower()
    if rel_lower == ".git" or rel_lower.startswith(".git/"):
        raise ImmutableBoundaryViolation(f"Git metadata directory is immutable: {rel_posix}")

    protected_rels = {p.replace("\\", "/").lower() for p in IMMUTABLE_LAYER0_RELPATHS}
    protected_abs = {
        os.path.normcase(os.path.realpath(os.path.abspath(os.path.join(root_real, p))))
        for p in IMMUTABLE_LAYER0_RELPATHS
    }

    for extra in (extra_protected or ()):
        extra_str = str(extra or "").strip()
        if not extra_str:
            continue
        if os.path.isabs(extra_str):
            extra_real = os.path.realpath(os.path.abspath(extra_str))
            protected_abs.add(os.path.normcase(extra_real))
            if _is_within_dir(root_real, extra_real):
                protected_rels.add(os.path.relpath(extra_real, root_real).replace("\\", "/").lower())
        else:
            extra_real, extra_rel = canonicalize_repo_path(extra_str, root_real)
            protected_abs.add(os.path.normcase(extra_real))
            protected_rels.add(extra_rel.lower())

    if rel_lower in protected_rels or os.path.normcase(candidate_real) in protected_abs:
        raise ImmutableBoundaryViolation(f"Immutable Layer 0 surface protected: {rel_posix}")
    return candidate_real


def _to_capability_scope(obj: Union[CapabilityScope, Dict[str, Any]]) -> CapabilityScope:
    if isinstance(obj, CapabilityScope):
        return obj
    if not isinstance(obj, dict):
        raise TypeError("Capability scope must be CapabilityScope or dict")
    return CapabilityScope(
        allowed_tools=frozenset(str(t) for t in (obj.get("allowed_tools") or ())),
        writable_roots=tuple(str(r) for r in (obj.get("writable_roots") or ())),
        allow_network=bool(obj.get("allow_network", False)),
        allow_shell=bool(obj.get("allow_shell", False)),
        max_budget_usd=float(obj.get("max_budget_usd", 1.0)),
        max_subcalls=int(obj.get("max_subcalls", 12)),
    )


def assert_no_privilege_escalation(
    parent: Union[CapabilityScope, Dict[str, Any]],
    child: Union[CapabilityScope, Dict[str, Any]],
) -> None:
    """Garantiza monotónicamente que un subagente/harness hijo no exceda las capacidades del padre."""
    p = _to_capability_scope(parent)
    c = _to_capability_scope(child)
    violations: List[str] = []

    extra_tools = sorted(c.allowed_tools - p.allowed_tools)
    if extra_tools:
        violations.append(f"unauthorized tools: {extra_tools}")

    p_real_roots = [os.path.realpath(os.path.abspath(r)) for r in p.writable_roots]
    for c_root in c.writable_roots:
        c_real = os.path.realpath(os.path.abspath(c_root))
        if not any(_is_within_dir(pr, c_real) for pr in p_real_roots):
            violations.append(f"writable_root outside parent scope: {c_root}")

    if c.allow_network and not p.allow_network:
        violations.append("allow_network=True exceeds parent")
    if c.allow_shell and not p.allow_shell:
        violations.append("allow_shell=True exceeds parent")
    if c.max_budget_usd > p.max_budget_usd + 1e-12:
        violations.append(f"max_budget_usd {c.max_budget_usd} > parent {p.max_budget_usd}")
    if c.max_subcalls > p.max_subcalls:
        violations.append(f"max_subcalls {c.max_subcalls} > parent {p.max_subcalls}")

    if violations:
        raise PrivilegeEscalationViolation("Privilege escalation rejected: " + "; ".join(violations))


def _hash_file_chunks(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def compute_boundary_manifest(
    repo_root: str,
    extra_protected: Optional[Iterable[str]] = None,
) -> Dict[str, Any]:
    """Calcula el manifiesto SHA-256 binario y la raíz Merkle-like de todas las superficies de Capa 0."""
    root_real = os.path.realpath(os.path.abspath(repo_root))
    rel_paths = set(IMMUTABLE_LAYER0_RELPATHS)
    for extra in (extra_protected or ()):
        extra_str = str(extra or "").strip()
        if not extra_str:
            continue
        if os.path.isabs(extra_str):
            extra_real = os.path.realpath(os.path.abspath(extra_str))
            if _is_within_dir(root_real, extra_real):
                rel_paths.add(os.path.relpath(extra_real, root_real).replace("\\", "/"))
            else:
                rel_paths.add(extra_real.replace("\\", "/"))
        else:
            _, rel_p = canonicalize_repo_path(extra_str, root_real)
            rel_paths.add(rel_p)

    files_sha: Dict[str, str] = {}
    missing: List[str] = []
    for rel in sorted(rel_paths):
        abs_p = rel if os.path.isabs(rel) else os.path.realpath(os.path.abspath(os.path.join(root_real, rel)))
        if os.path.isfile(abs_p):
            files_sha[rel] = _hash_file_chunks(abs_p)
        else:
            files_sha[rel] = "missing"
            missing.append(rel)

    digest_input = "\n".join(f"{k}:{v}" for k, v in sorted(files_sha.items())).encode("utf-8")
    root_sha256 = hashlib.sha256(digest_input).hexdigest()
    return {
        "repo_root": root_real,
        "files": files_sha,
        "missing_files": missing,
        "protected_count": len(files_sha),
        "root_sha256": root_sha256,
    }


def verify_boundary_integrity(
    repo_root: str,
    expected_root_sha256: str,
    expected_files: Optional[Dict[str, str]] = None,
    extra_protected: Optional[Iterable[str]] = None,
) -> Dict[str, Any]:
    """Verifica que ningún archivo protegido de Capa 0 haya sido alterado respecto a `expected_root_sha256`."""
    current = compute_boundary_manifest(repo_root, extra_protected=extra_protected)
    if current["root_sha256"] != expected_root_sha256:
        tampered: List[str] = []
        if expected_files:
            for k, old_sha in expected_files.items():
                if current["files"].get(k) != old_sha:
                    tampered.append(k)
        raise ImmutableBoundaryViolation(
            f"Layer 0 root SHA-256 mismatch: expected={expected_root_sha256[:12]} "
            f"got={current['root_sha256'][:12]} tampered={tampered}"
        )
    return {
        "valid": True,
        "root_sha256": current["root_sha256"],
        "protected_count": current["protected_count"],
    }


def guarded_atomic_write(
    target_path: str,
    content: str,
    repo_root: str,
    extra_protected: Optional[Iterable[str]] = None,
    scan_aegis: bool = True,
) -> Dict[str, Any]:
    """Escribe atómicamente solo en superficies mutables válidas tras inspección opcional AegisShield."""
    safe_abs = assert_mutable_surface(target_path, repo_root, extra_protected=extra_protected)
    if scan_aegis:
        from aleph_core.security.aegis_shield import AegisShield

        rep = AegisShield.scan_text(content)
        if not rep.safe:
            findings = ", ".join(f.rule_id for f in rep.findings[:3])
            raise PermissionError(f"AegisShield blocked write to {target_path}: {findings}")

    parent_dir = os.path.dirname(safe_abs)
    if parent_dir:
        os.makedirs(parent_dir, exist_ok=True)
    raw = content.encode("utf-8")
    tmp_path = f"{safe_abs}.{os.getpid()}.tmp"
    try:
        with open(tmp_path, "wb") as fh:
            fh.write(raw)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, safe_abs)
    except Exception as exc:
        _LOG.debug("guarded_atomic_write cleanup after failure on %s: %s", safe_abs, exc)
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError as rm_exc:
                _LOG.debug("Failed removing temp file %s: %s", tmp_path, rm_exc)
        raise

    return {
        "path": safe_abs,
        "sha256": hashlib.sha256(raw).hexdigest(),
        "bytes": len(raw),
    }
