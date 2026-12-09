"""Motor MIT RLM (Recursive Language Models) + Observation Masking sin eval/exec ni Context Rot."""
from __future__ import annotations

import ast
import datetime as _dt
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import shutil
import uuid
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

from aleph_core.config import get_runtime_dir
from aleph_core.router.dispatcher import estimate_bpe_tokens

_LOG = logging.getLogger(__name__)


class RLMBudgetExceededError(RuntimeError):
    """Superado max_depth o max_subcalls en recursive_map_reduce."""


class RLMWorkspaceError(ValueError):
    """Workspace inexistente o ruta de archivo inválida dentro del workspace."""


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with open(tmp, "wb") as fh:
        fh.write(text.encode("utf-8"))
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def _validate_relpath(rel: str, ws_dir: Path) -> Path:
    raw = str(rel or "").strip()
    if not raw or "\x00" in raw or os.path.isabs(raw) or ":" in os.path.splitdrive(raw)[0]:
        raise RLMWorkspaceError(f"Invalid relative workspace path: {rel}")
    norm_rel = raw.replace("\\", "/")
    if norm_rel.startswith("/") or ".." in Path(norm_rel).parts:
        raise RLMWorkspaceError(f"Traversal forbidden in workspace path: {rel}")
    cand = (ws_dir / norm_rel).resolve()
    ws_real = ws_dir.resolve()
    try:
        common = os.path.commonpath([os.path.normcase(str(ws_real)), os.path.normcase(str(cand))])
    except ValueError as exc:
        raise RLMWorkspaceError(f"Path escapes workspace: {rel}") from exc
    if common != os.path.normcase(str(ws_real)) or cand == ws_real:
        raise RLMWorkspaceError(f"Path escapes workspace: {rel}")
    return cand


class RLMContextOffloader:
    """Descarga entradas > 8,000 chars fuera del prompt con primitivas AST/slice/grep/map-reduce seguras."""

    MAX_HANDLE_BPE_TOKENS = 180

    def __init__(
        self,
        threshold_chars: int = 8000,
        max_depth: int = 3,
        max_subcalls: int = 12,
        workspace_root: Optional[str] = None,
    ):
        self.threshold_chars = int(threshold_chars)
        self.max_depth = max(0, int(max_depth))
        self.max_subcalls = max(1, int(max_subcalls))
        root = workspace_root if workspace_root else os.path.join(get_runtime_dir(), "rlm_workspaces")
        self.workspace_root = Path(root).resolve()

    def should_offload(self, text: str) -> bool:
        """Retorna True si el texto supera `threshold_chars` y debe descargarse al workspace."""
        return len(str(text or "")) > self.threshold_chars

    def _ws_dir(self, workspace_id: str) -> Path:
        clean_id = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(workspace_id or "")).strip("._")
        if not clean_id:
            raise RLMWorkspaceError("Invalid workspace_id")
        ws = (self.workspace_root / clean_id).resolve()
        if not ws.is_dir() or not (ws / "manifest.json").is_file():
            raise RLMWorkspaceError(f"Workspace not found: {workspace_id}")
        return ws

    def _load_manifest(self, ws: Path) -> Dict[str, Any]:
        try:
            return json.loads((ws / "manifest.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise RLMWorkspaceError(f"Corrupt workspace manifest in {ws}: {exc}") from exc

    def _build_handle_brief(
        self,
        workspace_id: str,
        total_chars: int,
        total_lines: int,
        file_names: List[str],
    ) -> Tuple[str, int]:
        def _render(names: List[str]) -> str:
            files_str = ", ".join(names) if names else "blob.txt"
            return (
                f"[RLM-WS] id={workspace_id} chars={total_chars} lines={total_lines} "
                f"files=[{files_str}] | ops: slice_lines, grep_pattern, extract_symbols, recursive_map_reduce"
            )

        top_names = [n[:48] for n in file_names[:5]]
        brief = _render(top_names)
        while len(top_names) > 1 and estimate_bpe_tokens(brief) > self.MAX_HANDLE_BPE_TOKENS:
            top_names.pop()
            brief = _render(top_names)
        if estimate_bpe_tokens(brief) > self.MAX_HANDLE_BPE_TOKENS:
            brief = (
                f"[RLM-WS] id={workspace_id} chars={total_chars} lines={total_lines} | "
                f"ops: slice_lines, grep_pattern, extract_symbols, recursive_map_reduce"
            )
        return brief, estimate_bpe_tokens(brief)

    def create_workspace(
        self,
        content_or_files: Union[str, Dict[str, str]],
        session_id: str = "default",
    ) -> Dict[str, Any]:
        """Guarda blobs masivos en disco bajo get_runtime_dir() devolviendo handle_brief <= 180 BPE."""
        safe_sid = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(session_id or "")).strip("._") or uuid.uuid4().hex[:8]
        workspace_id = f"{safe_sid[:32]}_{uuid.uuid4().hex[:8]}"
        ws_dir = (self.workspace_root / workspace_id).resolve()
        ws_dir.mkdir(parents=True, exist_ok=True)

        files_map: Dict[str, str]
        if isinstance(content_or_files, str):
            files_map = {"blob.txt": content_or_files}
        elif isinstance(content_or_files, dict) and content_or_files:
            files_map = {str(k): str(v) for k, v in content_or_files.items()}
        else:
            raise RLMWorkspaceError("content_or_files must be a non-empty string or dict")

        file_records: List[Dict[str, Any]] = []
        total_chars = 0
        total_lines = 0
        digest_parts: List[str] = []
        for relpath in sorted(files_map.keys()):
            norm_rel = relpath.replace("\\", "/")
            dest = _validate_relpath(norm_rel, ws_dir)
            text = files_map[relpath]
            _atomic_write_text(dest, text)
            f_sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
            f_lines = len(text.splitlines())
            f_chars = len(text)
            total_chars += f_chars
            total_lines += f_lines
            digest_parts.append(f"{norm_rel}:{f_sha}")
            file_records.append({
                "relpath": norm_rel,
                "chars": f_chars,
                "lines": f_lines,
                "sha256": f_sha,
            })

        content_sha256 = hashlib.sha256("\n".join(digest_parts).encode("utf-8")).hexdigest()
        manifest = {
            "workspace_id": workspace_id,
            "created_at_utc": _dt.datetime.now(_dt.timezone.utc).isoformat(),
            "total_chars": total_chars,
            "total_lines": total_lines,
            "content_sha256": content_sha256,
            "files": file_records,
        }
        _atomic_write_text(ws_dir / "manifest.json", json.dumps(manifest, indent=2, ensure_ascii=False))

        brief, brief_bpe = self._build_handle_brief(
            workspace_id,
            total_chars,
            total_lines,
            [r["relpath"] for r in file_records],
        )
        return {
            "workspace_id": workspace_id,
            "workspace_dir": str(ws_dir),
            "total_chars": total_chars,
            "total_lines": total_lines,
            "content_sha256": content_sha256,
            "handle_brief": brief,
            "handle_brief_bpe_tokens": brief_bpe,
        }

    def slice_lines(
        self,
        workspace_id: str,
        start_line: int,
        end_line: int,
        file_rel: str = "blob.txt",
        max_lines: int = 200,
    ) -> Dict[str, Any]:
        """Lee un rango acotado de líneas (1-indexed inclusivo) sin re-inundar la ventana."""
        s_line = int(start_line)
        e_line = int(end_line)
        if s_line < 1 or e_line < s_line:
            raise RLMWorkspaceError(f"Invalid line range: {start_line}..{end_line}")
        ws = self._ws_dir(workspace_id)
        target = _validate_relpath(file_rel, ws)
        if not target.is_file():
            raise RLMWorkspaceError(f"File missing in workspace: {file_rel}")

        all_lines = target.read_text(encoding="utf-8").splitlines()
        total_lines = len(all_lines)
        effective_end = min(e_line, s_line + max(1, int(max_lines)) - 1)
        truncated = effective_end < e_line
        sliced = all_lines[s_line - 1 : min(effective_end, total_lines)]
        return {
            "workspace_id": workspace_id,
            "file_rel": file_rel.replace("\\", "/"),
            "start_line": s_line,
            "end_line": min(effective_end, total_lines),
            "total_lines": total_lines,
            "truncated": truncated,
            "content": "\n".join(sliced),
        }

    def grep_pattern(
        self,
        workspace_id: str,
        pattern: str,
        max_hits: int = 20,
        context_lines: int = 1,
        file_rel: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Busca coincidencias regex deterministas con tope anti-ReDoS y líneas acotadas <= 400 chars."""
        pat = str(pattern or "")
        if not pat or len(pat) > 256:
            raise RLMWorkspaceError("Regex pattern must be 1..256 characters")
        try:
            rx = re.compile(pat)
        except re.error as exc:
            raise RLMWorkspaceError(f"Invalid regex pattern: {exc}") from exc

        limit_hits = max(1, min(int(max_hits), 100))
        ctx_n = max(0, min(int(context_lines), 5))
        ws = self._ws_dir(workspace_id)
        manifest = self._load_manifest(ws)

        relpaths = [file_rel.replace("\\", "/")] if file_rel else [f["relpath"] for f in manifest.get("files", [])]
        hits: List[Dict[str, Any]] = []
        for rel in relpaths:
            fpath = _validate_relpath(rel, ws)
            if not fpath.is_file():
                continue
            lines = fpath.read_text(encoding="utf-8").splitlines()
            for idx, ln in enumerate(lines):
                if rx.search(ln):
                    before = [lines[j][:400] for j in range(max(0, idx - ctx_n), idx)]
                    after = [lines[j][:400] for j in range(idx + 1, min(len(lines), idx + 1 + ctx_n))]
                    hits.append({
                        "file_rel": rel,
                        "line_no": idx + 1,
                        "line_text": ln[:400],
                        "context_before": before,
                        "context_after": after,
                    })
                    if len(hits) >= limit_hits:
                        return hits
        return hits

    def extract_python_symbols(self, workspace_id: str, file_rel: str = "blob.txt") -> List[Dict[str, Any]]:
        """Extrae clases y funciones mediante ast.parse sin usar eval/exec."""
        ws = self._ws_dir(workspace_id)
        target = _validate_relpath(file_rel, ws)
        if not target.is_file():
            raise RLMWorkspaceError(f"File missing in workspace: {file_rel}")
        src = target.read_text(encoding="utf-8")
        try:
            tree = ast.parse(src, filename=file_rel)
        except SyntaxError as exc:
            _LOG.debug("extract_python_symbols SyntaxError in %s: %s", file_rel, exc)
            return []

        symbols: List[Dict[str, Any]] = []

        def _visit(node: ast.AST, prefix: str = "") -> None:
            for child in ast.iter_child_nodes(node):
                if isinstance(child, ast.ClassDef):
                    qual = f"{prefix}.{child.name}" if prefix else child.name
                    doc = (ast.get_docstring(child) or "").splitlines()[0][:120] if ast.get_docstring(child) else ""
                    symbols.append({
                        "kind": "ClassDef",
                        "name": child.name,
                        "qualname": qual,
                        "args": [],
                        "start_line": int(child.lineno),
                        "end_line": int(getattr(child, "end_lineno", child.lineno)),
                        "docstring_first_line": doc,
                    })
                    _visit(child, qual)
                elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    qual = f"{prefix}.{child.name}" if prefix else child.name
                    args = [a.arg for a in child.args.posonlyargs + child.args.args + child.args.kwonlyargs]
                    doc = (ast.get_docstring(child) or "").splitlines()[0][:120] if ast.get_docstring(child) else ""
                    symbols.append({
                        "kind": type(child).__name__,
                        "name": child.name,
                        "qualname": qual,
                        "args": args,
                        "start_line": int(child.lineno),
                        "end_line": int(getattr(child, "end_lineno", child.lineno)),
                        "docstring_first_line": doc,
                    })
                    _visit(child, qual)

        _visit(tree)
        return symbols

    def extract_symbols(self, workspace_id: str, file_rel: str = "blob.txt") -> List[Dict[str, Any]]:
        """Extrae símbolos políglotas (Py/TS/TSX/JS/Rust/Go/SQL) delegando a polyglot_lsp."""
        from dataclasses import asdict
        from aleph_core.router.polyglot_lsp import extract_symbols_from_source

        ws = self._ws_dir(workspace_id)
        target = _validate_relpath(file_rel, ws)
        if not target.is_file():
            raise RLMWorkspaceError(f"File missing in workspace: {file_rel}")
        src = target.read_text(encoding="utf-8", errors="ignore")
        return [asdict(sym) for sym in extract_symbols_from_source(src, file_rel)]

    def recursive_map_reduce(
        self,
        workspace_id: str,
        map_fn: Callable[[str, int], Any],
        reduce_fn: Callable[[List[Any]], Any],
        file_rel: str = "blob.txt",
        chunk_chars: int = 4000,
        overlap_chars: int = 200,
        depth: int = 0,
        _budget_state: Optional[Dict[str, int]] = None,
    ) -> Dict[str, Any]:
        """Procesa archivos extensos por chunks con topes duros de profundidad y sub-llamadas."""
        c_chars = int(chunk_chars)
        o_chars = int(overlap_chars)
        if c_chars < 200 or not (0 <= o_chars < c_chars):
            raise RLMWorkspaceError(f"Invalid chunk/overlap params: chunk_chars={c_chars}, overlap_chars={o_chars}")
        if depth > self.max_depth:
            raise RLMBudgetExceededError(f"Max recursion depth exceeded: {depth} > {self.max_depth}")

        ws = self._ws_dir(workspace_id)
        target = _validate_relpath(file_rel, ws)
        if not target.is_file():
            raise RLMWorkspaceError(f"File missing in workspace: {file_rel}")

        state = _budget_state if _budget_state is not None else {"subcalls": 0}
        text = target.read_text(encoding="utf-8")
        step = c_chars - o_chars
        chunks: List[str] = []
        if not text:
            chunks = [""]
        else:
            pos = 0
            n_len = len(text)
            while pos < n_len:
                chunks.append(text[pos : pos + c_chars])
                if pos + c_chars >= n_len:
                    break
                pos += step

        mapped: List[Any] = []
        for idx, chunk in enumerate(chunks):
            state["subcalls"] += 1
            if state["subcalls"] > self.max_subcalls:
                raise RLMBudgetExceededError(f"Max subcalls exceeded: {state['subcalls']} > {self.max_subcalls}")
            mapped.append(map_fn(chunk, idx))

        reduced = reduce_fn(mapped)
        return {
            "result": reduced,
            "chunks_processed": len(mapped),
            "subcalls_used": state["subcalls"],
            "depth": depth,
        }

    def cleanup_workspace(self, workspace_id: str) -> bool:
        """Elimina limpiamente un workspace temporal bajo workspace_root."""
        clean_id = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(workspace_id or "")).strip("._")
        if not clean_id:
            return False
        ws = (self.workspace_root / clean_id).resolve()
        if ws.is_dir():
            shutil.rmtree(ws, ignore_errors=True)
            return True
        return False


def mask_stale_observations(
    turns: List[Dict[str, Any]],
    keep_recent: int = 4,
    max_chars_per_masked: int = 140,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Enmascara observaciones antiguas bajo puntero SHA-256 preservando acciones y últimos N turnos intactos."""
    cutoff = max(0, len(turns) - max(0, int(keep_recent)))
    masked_list: List[Dict[str, Any]] = []
    chars_before = 0
    chars_after = 0
    turns_masked = 0

    for idx, turn in enumerate(turns):
        copied = dict(turn)
        obs = str(copied.get("observation", ""))
        chars_before += len(obs)
        if idx < cutoff and len(obs) > max_chars_per_masked:
            obs_sha = hashlib.sha256(obs.encode("utf-8")).hexdigest()[:12]
            preview = re.sub(r"\s+", " ", obs).strip()[:50]
            ws_hint = f" workspace={copied['workspace_id']}" if copied.get("workspace_id") else ""
            seq_num = copied.get("seq", idx + 1)
            masked_obs = (
                f'[MASKED_OBS seq={seq_num} sha256={obs_sha} '
                f'orig_chars={len(obs)}{ws_hint} preview="{preview}..."]'
            )
            copied["observation"] = masked_obs
            chars_after += len(masked_obs)
            turns_masked += 1
        else:
            chars_after += len(obs)
        masked_list.append(copied)

    reduction_pct = round(((chars_before - chars_after) / chars_before) * 100.0, 2) if chars_before > 0 else 0.0
    stats = {
        "turns_total": len(turns),
        "turns_masked": turns_masked,
        "turns_preserved": len(turns) - turns_masked,
        "chars_before": chars_before,
        "chars_after": chars_after,
        "reduction_pct": reduction_pct,
    }
    return masked_list, stats
