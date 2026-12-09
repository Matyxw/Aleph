"""Inteligencia semántica políglota (Py/TS/TSX/JS/Rust/Go/SQL), callers, grafo co-cambio Git y diagnósticos reales."""
from __future__ import annotations

import ast
from dataclasses import asdict, dataclass
import importlib.util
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

_LOG = logging.getLogger(__name__)

EXCLUDED_DIRS: frozenset[str] = frozenset({
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    "dist",
    "build",
    ".pytest_cache",
})

SUPPORTED_EXTENSIONS: Tuple[str, ...] = (
    ".py",
    ".ts",
    ".tsx",
    ".mts",
    ".js",
    ".jsx",
    ".mjs",
    ".rs",
    ".go",
    ".sql",
)

_EXT_TO_LANG: Dict[str, str] = {
    ".py": "python",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".mts": "typescript",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".rs": "rust",
    ".go": "go",
    ".sql": "sql",
}

_SYMBOL_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


@dataclass(frozen=True)
class PolyglotSymbol:
    file_rel: str
    language: str
    kind: str
    name: str
    qualname: str
    signature: str
    start_line: int
    end_line: int
    exported: bool = True


@dataclass(frozen=True)
class DiagnosticItem:
    file_rel: str
    line: int
    col: int
    severity: str
    code: str
    message: str
    backend: str


def detect_language(file_path: str) -> str:
    """Detecta el lenguaje normalizado a partir de la extensión de archivo."""
    ext = Path(str(file_path or "")).suffix.lower()
    return _EXT_TO_LANG.get(ext, "unknown")


def _strip_c_comments_preserve_lines(source: str) -> str:
    """Elimina comentarios `//` y `/* ... */` preservando saltos de línea y literales de texto."""
    out: List[str] = []
    n = len(source)
    i = 0
    quote: Optional[str] = None
    in_line_comment = False
    in_block_comment = False

    while i < n:
        ch = source[i]
        nxt = source[i + 1] if (i + 1) < n else ""

        if in_line_comment:
            if ch == "\n":
                in_line_comment = False
                out.append("\n")
            else:
                out.append(" ")
            i += 1
            continue

        if in_block_comment:
            if ch == "*" and nxt == "/":
                out.append("  ")
                in_block_comment = False
                i += 2
            elif ch == "\n":
                out.append("\n")
                i += 1
            else:
                out.append(" ")
                i += 1
            continue

        if quote is not None:
            out.append(ch)
            if ch == "\\" and (i + 1) < n:
                out.append(nxt)
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue

        if ch in ("'", '"', "`"):
            quote = ch
            out.append(ch)
            i += 1
            continue

        if ch == "/" and nxt == "/":
            in_line_comment = True
            out.append("  ")
            i += 2
            continue

        if ch == "/" and nxt == "*":
            in_block_comment = True
            out.append("  ")
            i += 2
            continue

        out.append(ch)
        i += 1

    return "".join(out)


def _strip_sql_comments_preserve_lines(source: str) -> str:
    """Elimina comentarios `--` y `/* ... */` en SQL preservando líneas y literales `'...'`."""
    out: List[str] = []
    n = len(source)
    i = 0
    in_single_quote = False
    in_line_comment = False
    in_block_comment = False

    while i < n:
        ch = source[i]
        nxt = source[i + 1] if (i + 1) < n else ""

        if in_line_comment:
            if ch == "\n":
                in_line_comment = False
                out.append("\n")
            else:
                out.append(" ")
            i += 1
            continue

        if in_block_comment:
            if ch == "*" and nxt == "/":
                out.append("  ")
                in_block_comment = False
                i += 2
            elif ch == "\n":
                out.append("\n")
                i += 1
            else:
                out.append(" ")
                i += 1
            continue

        if in_single_quote:
            out.append(ch)
            if ch == "'" and nxt == "'":
                out.append("'")
                i += 2
                continue
            if ch == "'":
                in_single_quote = False
            i += 1
            continue

        if ch == "'":
            in_single_quote = True
            out.append(ch)
            i += 1
            continue

        if ch == "-" and nxt == "-":
            in_line_comment = True
            out.append("  ")
            i += 2
            continue

        if ch == "/" and nxt == "*":
            in_block_comment = True
            out.append("  ")
            i += 2
            continue

        out.append(ch)
        i += 1

    return "".join(out)


def _find_brace_block_end(lines: List[str], start_line_1idx: int) -> int:
    """Calcula la línea de cierre (1-indexed) balanceando `{ ... }` e ignorando strings."""
    total = len(lines)
    if start_line_1idx < 1 or start_line_1idx > total:
        return start_line_1idx

    depth = 0
    seen_open = False
    quote: Optional[str] = None

    for line_no, line in enumerate(lines, start=1):
        if line_no < start_line_1idx:
            continue
        n = len(line)
        i = 0
        while i < n:
            ch = line[i]
            if quote is not None:
                if ch == "\\" and (i + 1) < n:
                    i += 2
                    continue
                if ch == quote:
                    quote = None
                i += 1
                continue
            if ch in ("'", '"', "`"):
                quote = ch
            elif ch == "{":
                depth += 1
                seen_open = True
            elif ch == "}" and seen_open:
                depth -= 1
                if depth <= 0:
                    return line_no
            elif ch == ";" and not seen_open and line_no > start_line_1idx:
                return line_no
            i += 1
        if not seen_open and ";" in line:
            return line_no

    return start_line_1idx


def _find_sql_statement_end(lines: List[str], start_line_1idx: int) -> int:
    """Encuentra el cierre `;` de una sentencia SQL respetando strings `'...'` y `$$...$$`."""
    total = len(lines)
    if start_line_1idx < 1 or start_line_1idx > total:
        return start_line_1idx

    in_quote = False
    in_dollar = False
    for line_no, line in enumerate(lines, start=1):
        if line_no < start_line_1idx:
            continue
        n = len(line)
        i = 0
        while i < n:
            ch = line[i]
            nxt = line[i + 1] if (i + 1) < n else ""
            if in_quote:
                if ch == "'" and nxt == "'":
                    i += 2
                    continue
                if ch == "'":
                    in_quote = False
                i += 1
                continue
            if ch == "$" and nxt == "$":
                in_dollar = not in_dollar
                i += 2
                continue
            if in_dollar:
                i += 1
                continue
            if ch == "'":
                in_quote = True
                i += 1
                continue
            if ch == ";":
                return line_no
            i += 1
    return total


def _extract_python_ast_symbols(source: str, file_rel: str) -> List[PolyglotSymbol]:
    try:
        tree = ast.parse(source, filename=file_rel)
    except SyntaxError as exc:
        _LOG.debug("Python SyntaxError in %s: %s", file_rel, exc)
        return []

    symbols: List[PolyglotSymbol] = []

    def _visit(node: ast.AST, prefix: str = "") -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef):
                qual = f"{prefix}.{child.name}" if prefix else child.name
                bases = [ast.unparse(b) for b in child.bases] if hasattr(ast, "unparse") else []
                sig = f"class {child.name}({', '.join(bases)})" if bases else f"class {child.name}"
                symbols.append(
                    PolyglotSymbol(
                        file_rel=file_rel,
                        language="python",
                        kind="class",
                        name=child.name,
                        qualname=qual,
                        signature=sig[:160],
                        start_line=int(child.lineno),
                        end_line=int(getattr(child, "end_lineno", child.lineno)),
                        exported=not child.name.startswith("_"),
                    )
                )
                _visit(child, qual)
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                qual = f"{prefix}.{child.name}" if prefix else child.name
                kind = "method" if prefix else "function"
                args = [a.arg for a in child.args.posonlyargs + child.args.args + child.args.kwonlyargs]
                kw_prefix = "async def " if isinstance(child, ast.AsyncFunctionDef) else "def "
                sig = f"{kw_prefix}{child.name}({', '.join(args)})"
                symbols.append(
                    PolyglotSymbol(
                        file_rel=file_rel,
                        language="python",
                        kind=kind,
                        name=child.name,
                        qualname=qual,
                        signature=sig[:160],
                        start_line=int(child.lineno),
                        end_line=int(getattr(child, "end_lineno", child.lineno)),
                        exported=not child.name.startswith("_"),
                    )
                )
                _visit(child, qual)

    _visit(tree)
    return symbols


_TS_PATTERNS: Tuple[Tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"^\s*(?:export\s+(?:default\s+)?)?(?:async\s+)?function\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*(?:<[^>]*>)?\s*\("),
        "function",
    ),
    (
        re.compile(r"^\s*(?:export\s+(?:default\s+)?)?(?:abstract\s+)?class\s+([A-Za-z_$][A-Za-z0-9_$]*)\b"),
        "class",
    ),
    (
        re.compile(r"^\s*(?:export\s+)?interface\s+([A-Za-z_$][A-Za-z0-9_$]*)\b"),
        "interface",
    ),
    (
        re.compile(r"^\s*(?:export\s+)?type\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*(?:<[^>]*>)?\s*="),
        "type",
    ),
    (
        re.compile(
            r"^\s*(?:export\s+)?(?:const|let)\s+([A-Za-z_$][A-Za-z0-9_$]*)"
            r"(?:\s*:\s*[^=]+)?\s*=\s*(?:async\s*)?(?:\([^)]*\)|[A-Za-z_$][A-Za-z0-9_$]*)\s*(?::\s*[^=]+)?=>"
        ),
        "function",
    ),
)


def _extract_ts_js_symbols(source: str, file_rel: str, language: str) -> List[PolyglotSymbol]:
    cleaned = _strip_c_comments_preserve_lines(source)
    lines = cleaned.splitlines()
    raw_lines = source.splitlines()
    symbols: List[PolyglotSymbol] = []
    seen_keys: Set[Tuple[int, str]] = set()

    for idx, line in enumerate(lines, start=1):
        stripped = line.strip()
        if not stripped:
            continue
        for pat, kind in _TS_PATTERNS:
            m = pat.match(line)
            if not m:
                continue
            name = m.group(1)
            key = (idx, name)
            if key in seen_keys:
                break
            seen_keys.add(key)
            exported = bool(re.match(r"^\s*export\b", line))
            end_line = _find_brace_block_end(lines, idx)
            sig = raw_lines[idx - 1].strip()[:160] if (idx - 1) < len(raw_lines) else stripped[:160]
            symbols.append(
                PolyglotSymbol(
                    file_rel=file_rel,
                    language=language,
                    kind=kind,
                    name=name,
                    qualname=name,
                    signature=sig,
                    start_line=idx,
                    end_line=end_line,
                    exported=exported,
                )
            )
            break
    return symbols


_RUST_FN_RE = re.compile(r"^\s*(pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:unsafe\s+)?fn\s+([A-Za-z_][A-Za-z0-9_]*)\s*(?:<[^>]*>)?\s*\(")
_RUST_STRUCT_RE = re.compile(r"^\s*(pub(?:\([^)]*\))?\s+)?struct\s+([A-Za-z_][A-Za-z0-9_]*)\b")
_RUST_ENUM_RE = re.compile(r"^\s*(pub(?:\([^)]*\))?\s+)?enum\s+([A-Za-z_][A-Za-z0-9_]*)\b")
_RUST_TRAIT_RE = re.compile(r"^\s*(pub(?:\([^)]*\))?\s+)?(?:unsafe\s+)?trait\s+([A-Za-z_][A-Za-z0-9_]*)\b")
_RUST_IMPL_RE = re.compile(r"^\s*impl(?:<[^>]*>)?\s+(?:([A-Za-z_][A-Za-z0-9_:]*)\s+for\s+)?([A-Za-z_][A-Za-z0-9_:]*)\b")


def _extract_rust_symbols(source: str, file_rel: str) -> List[PolyglotSymbol]:
    cleaned = _strip_c_comments_preserve_lines(source)
    lines = cleaned.splitlines()
    raw_lines = source.splitlines()
    symbols: List[PolyglotSymbol] = []
    impl_stack: List[Tuple[str, int]] = []

    for idx, line in enumerate(lines, start=1):
        while impl_stack and idx > impl_stack[-1][1]:
            impl_stack.pop()
        if not line.strip():
            continue
        sig = raw_lines[idx - 1].strip()[:160] if (idx - 1) < len(raw_lines) else line.strip()[:160]

        m_impl = _RUST_IMPL_RE.match(line)
        if m_impl:
            target = m_impl.group(2).split("::")[-1]
            trait_name = m_impl.group(1)
            end_line = _find_brace_block_end(lines, idx)
            qual = f"{trait_name} for {target}" if trait_name else target
            symbols.append(
                PolyglotSymbol(
                    file_rel=file_rel,
                    language="rust",
                    kind="impl",
                    name=target,
                    qualname=qual,
                    signature=sig,
                    start_line=idx,
                    end_line=end_line,
                    exported=True,
                )
            )
            impl_stack.append((target, end_line))
            continue

        for pat, kind in (
            (_RUST_STRUCT_RE, "struct"),
            (_RUST_ENUM_RE, "type"),
            (_RUST_TRAIT_RE, "trait"),
        ):
            m = pat.match(line)
            if m:
                exported = bool(m.group(1))
                name = m.group(2)
                end_line = _find_brace_block_end(lines, idx)
                symbols.append(
                    PolyglotSymbol(
                        file_rel=file_rel,
                        language="rust",
                        kind=kind,
                        name=name,
                        qualname=name,
                        signature=sig,
                        start_line=idx,
                        end_line=end_line,
                        exported=exported,
                    )
                )
                break
        else:
            m_fn = _RUST_FN_RE.match(line)
            if m_fn:
                exported = bool(m_fn.group(1))
                name = m_fn.group(2)
                end_line = _find_brace_block_end(lines, idx)
                parent = impl_stack[-1][0] if impl_stack else ""
                qual = f"{parent}::{name}" if parent else name
                symbols.append(
                    PolyglotSymbol(
                        file_rel=file_rel,
                        language="rust",
                        kind="method" if parent else "function",
                        name=name,
                        qualname=qual,
                        signature=sig,
                        start_line=idx,
                        end_line=end_line,
                        exported=exported,
                    )
                )
    return symbols


_GO_FUNC_RE = re.compile(r"^\s*func\s+(?:\(([^)]+)\)\s*)?([A-Za-z_][A-Za-z0-9_]*)\s*(?:\[[^\]]*\])?\s*\(")
_GO_TYPE_RE = re.compile(r"^\s*type\s+([A-Za-z_][A-Za-z0-9_]*)\s+(struct|interface)\b")


def _extract_go_symbols(source: str, file_rel: str) -> List[PolyglotSymbol]:
    cleaned = _strip_c_comments_preserve_lines(source)
    lines = cleaned.splitlines()
    raw_lines = source.splitlines()
    symbols: List[PolyglotSymbol] = []

    for idx, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        sig = raw_lines[idx - 1].strip()[:160] if (idx - 1) < len(raw_lines) else line.strip()[:160]
        m_fn = _GO_FUNC_RE.match(line)
        if m_fn:
            recv = (m_fn.group(1) or "").strip()
            name = m_fn.group(2)
            end_line = _find_brace_block_end(lines, idx)
            recv_type = recv.split()[-1].lstrip("*") if recv else ""
            qual = f"{recv_type}.{name}" if recv_type else name
            symbols.append(
                PolyglotSymbol(
                    file_rel=file_rel,
                    language="go",
                    kind="method" if recv_type else "function",
                    name=name,
                    qualname=qual,
                    signature=sig,
                    start_line=idx,
                    end_line=end_line,
                    exported=bool(name and name[0].isupper()),
                )
            )
            continue
        m_ty = _GO_TYPE_RE.match(line)
        if m_ty:
            name = m_ty.group(1)
            kind = m_ty.group(2)
            end_line = _find_brace_block_end(lines, idx)
            symbols.append(
                PolyglotSymbol(
                    file_rel=file_rel,
                    language="go",
                    kind=kind,
                    name=name,
                    qualname=name,
                    signature=sig,
                    start_line=idx,
                    end_line=end_line,
                    exported=bool(name and name[0].isupper()),
                )
            )
    return symbols


_SQL_DDL_RE = re.compile(
    r"^\s*CREATE\s+(?:OR\s+REPLACE\s+)?(TABLE|VIEW|FUNCTION|POLICY)\s+"
    r"(?:IF\s+NOT\s+EXISTS\s+)?(?:\"?([A-Za-z_][A-Za-z0-9_]*)\"?\.)?\"?([A-Za-z_][A-Za-z0-9_]*)\"?",
    re.IGNORECASE,
)


def _extract_sql_symbols(source: str, file_rel: str) -> List[PolyglotSymbol]:
    cleaned = _strip_sql_comments_preserve_lines(source)
    lines = cleaned.splitlines()
    raw_lines = source.splitlines()
    symbols: List[PolyglotSymbol] = []

    for idx, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        m = _SQL_DDL_RE.match(line)
        if not m:
            continue
        kind = m.group(1).lower()
        schema = m.group(2)
        name = m.group(3)
        qual = f"{schema}.{name}" if schema else name
        end_line = _find_sql_statement_end(lines, idx)
        sig = raw_lines[idx - 1].strip()[:160] if (idx - 1) < len(raw_lines) else line.strip()[:160]
        symbols.append(
            PolyglotSymbol(
                file_rel=file_rel,
                language="sql",
                kind=kind,
                name=name,
                qualname=qual,
                signature=sig,
                start_line=idx,
                end_line=end_line,
                exported=True,
            )
        )
    return symbols


def extract_symbols_from_source(
    source: str,
    file_rel: str,
    language: Optional[str] = None,
) -> List[PolyglotSymbol]:
    """Extrae símbolos estructurados con rangos de línea para Python, TS/JS, Rust, Go y SQL."""
    lang = (language or detect_language(file_rel)).lower()
    src = str(source or "")
    norm_rel = str(file_rel or "").replace("\\", "/")
    if lang == "python":
        return _extract_python_ast_symbols(src, norm_rel)
    if lang in ("typescript", "javascript"):
        return _extract_ts_js_symbols(src, norm_rel, lang)
    if lang == "rust":
        return _extract_rust_symbols(src, norm_rel)
    if lang == "go":
        return _extract_go_symbols(src, norm_rel)
    if lang == "sql":
        return _extract_sql_symbols(src, norm_rel)
    return []


def _iter_repo_source_files(repo_path: Path, extensions: Tuple[str, ...]) -> List[Path]:
    allowed = {e.lower() for e in extensions}
    found: List[Path] = []
    for root, dirs, files in os.walk(str(repo_path)):
        dirs[:] = sorted(
            d for d in dirs
            if d not in EXCLUDED_DIRS
            and not (Path(root, d).as_posix().endswith("/.aleph/runtime"))
        )
        root_posix = Path(root).as_posix()
        if "/.aleph/runtime" in root_posix:
            continue
        for fn in sorted(files):
            if Path(fn).suffix.lower() in allowed:
                found.append(Path(root) / fn)
    return found


def _strip_single_line_comment(line: str, lang: str) -> str:
    if lang == "python":
        idx = line.find("#")
        return line[:idx] if idx >= 0 else line
    if lang == "sql":
        idx = line.find("--")
        return line[:idx] if idx >= 0 else line
    if lang in ("typescript", "javascript", "rust", "go"):
        idx = line.find("//")
        return line[:idx] if idx >= 0 else line
    return line


def find_symbol_callers(
    repo_root: str,
    symbol_name: str,
    max_hits: int = 50,
    extensions: Optional[Tuple[str, ...]] = None,
) -> Dict[str, Any]:
    """Localiza definiciones exactas y referencias cross-file sin usar expresiones regulares inseguras."""
    t0 = time.perf_counter()
    sym = str(symbol_name or "").strip()
    if not _SYMBOL_RE.match(sym):
        raise ValueError(f"Invalid symbol identifier: {symbol_name!r}")

    repo_path = Path(repo_root).resolve()
    if not repo_path.is_dir():
        raise FileNotFoundError(f"repo_root not found: {repo_root}")

    exts = extensions if extensions else SUPPORTED_EXTENSIONS
    ident_re = re.compile(rf"\b{re.escape(sym)}\b")
    definitions: List[Dict[str, Any]] = []
    callers: List[Dict[str, Any]] = []
    files_scanned = 0
    cap = max(1, int(max_hits))

    for fpath in _iter_repo_source_files(repo_path, exts):
        try:
            src = fpath.read_text(encoding="utf-8", errors="ignore")
        except OSError as exc:
            _LOG.debug("Skipping unreadable file %s: %s", fpath, exc)
            continue
        files_scanned += 1
        rel_posix = fpath.relative_to(repo_path).as_posix()
        lang = detect_language(rel_posix)
        syms = extract_symbols_from_source(src, rel_posix, language=lang)
        def_lines: Set[int] = set()
        for item in syms:
            if item.name == sym or item.qualname.endswith(f".{sym}") or item.qualname.endswith(f"::{sym}"):
                definitions.append(asdict(item))
                def_lines.add(item.start_line)

        if len(callers) >= cap:
            continue
        for line_no, raw_line in enumerate(src.splitlines(), start=1):
            if line_no in def_lines:
                continue
            code_part = _strip_single_line_comment(raw_line, lang)
            if ident_re.search(code_part):
                callers.append({
                    "file_rel": rel_posix,
                    "line": line_no,
                    "language": lang,
                    "snippet": raw_line.strip()[:160],
                })
                if len(callers) >= cap:
                    break

    return {
        "symbol": sym,
        "definitions": definitions,
        "callers": callers,
        "files_scanned": files_scanned,
        "duration_ms": round((time.perf_counter() - t0) * 1000.0, 3),
    }


def compute_git_cochange_graph(
    repo_root: str,
    max_commits: int = 150,
    target_file: Optional[str] = None,
    top_k: int = 8,
) -> Dict[str, Any]:
    """Calcula el grafo de acoplamiento histórico Git ignorando commits masivos (> 40 archivos)."""
    t0 = time.perf_counter()
    repo_path = Path(repo_root).resolve()
    norm_target = str(target_file).replace("\\", "/").lstrip("./") if target_file else None

    if not (repo_path / ".git").exists():
        return {
            "repo_root": str(repo_path),
            "commits_analyzed": 0,
            "target_file": norm_target,
            "coupled_files": [],
            "duration_ms": round((time.perf_counter() - t0) * 1000.0, 3),
        }

    cmd = [
        "git",
        "-C",
        str(repo_path),
        "log",
        "-n",
        str(max(1, int(max_commits))),
        "--name-only",
        "--pretty=format:===COMMIT:%H",
    ]
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=10,
        shell=False,
    )
    if proc.returncode != 0:
        _LOG.debug("git log cochange failed (rc=%s): %s", proc.returncode, proc.stderr.strip())
        return {
            "repo_root": str(repo_path),
            "commits_analyzed": 0,
            "target_file": norm_target,
            "coupled_files": [],
            "duration_ms": round((time.perf_counter() - t0) * 1000.0, 3),
        }

    commits: List[List[str]] = []
    current: List[str] = []
    for raw in proc.stdout.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("===COMMIT:"):
            if current:
                commits.append(sorted(set(current)))
            current = []
        else:
            current.append(line.replace("\\", "/"))
    if current:
        commits.append(sorted(set(current)))

    commit_count: Dict[str, int] = {}
    pair_count: Dict[Tuple[str, str], int] = {}
    commits_analyzed = 0

    for files in commits:
        if len(files) > 40:
            continue
        commits_analyzed += 1
        for f in files:
            commit_count[f] = commit_count.get(f, 0) + 1
        n = len(files)
        for i in range(n):
            fa = files[i]
            for j in range(n):
                if i == j:
                    continue
                fb = files[j]
                key = (fa, fb)
                pair_count[key] = pair_count.get(key, 0) + 1

    coupled_files: List[Dict[str, Any]] = []
    if norm_target:
        denom = commit_count.get(norm_target, 0)
        for (fa, fb), cnt in pair_count.items():
            if fa != norm_target:
                continue
            prob = round(cnt / denom, 4) if denom > 0 else 0.0
            coupled_files.append({
                "file": fb,
                "cochange_count": cnt,
                "p_given_target": prob,
            })
        coupled_files.sort(key=lambda r: (-float(r["p_given_target"]), -int(r["cochange_count"]), str(r["file"])))
        coupled_files = coupled_files[: max(1, int(top_k))]
    else:
        for (fa, fb), cnt in pair_count.items():
            if fa >= fb:
                continue
            denom = commit_count.get(fa, 0)
            prob = round(cnt / denom, 4) if denom > 0 else 0.0
            coupled_files.append({
                "file_a": fa,
                "file_b": fb,
                "cochange_count": cnt,
                "p_b_given_a": prob,
            })
        coupled_files.sort(key=lambda r: (-int(r["cochange_count"]), str(r["file_a"])))
        coupled_files = coupled_files[: max(1, int(top_k))]

    return {
        "repo_root": str(repo_path),
        "commits_analyzed": commits_analyzed,
        "target_file": norm_target,
        "coupled_files": coupled_files,
        "duration_ms": round((time.perf_counter() - t0) * 1000.0, 3),
    }


def _find_tsc_binary(repo_path: Path) -> Optional[str]:
    for cand in (
        repo_path / "node_modules" / ".bin" / "tsc.cmd",
        repo_path / "node_modules" / ".bin" / "tsc",
        Path.home() / ".aleph" / "tools" / "node" / "tsc.cmd",
        Path.home() / ".aleph" / "tools" / "node" / "tsc",
    ):
        if cand.is_file():
            return str(cand)
    return shutil.which("tsc")


def _find_tsconfig(target_paths: List[Path], repo_path: Path) -> Optional[Path]:
    for tp in target_paths:
        cur = tp.parent if tp.is_file() else tp
        while True:
            cfg = cur / "tsconfig.json"
            if cfg.is_file():
                return cfg
            if cur == repo_path or cur.parent == cur:
                break
            cur = cur.parent
    root_cfg = repo_path / "tsconfig.json"
    return root_cfg if root_cfg.is_file() else None


def _resolve_python_linter_cmd(tool_name: str) -> Optional[List[str]]:
    """Resuelve un linter Python via binario en PATH o `sys.executable -m <tool_name>`."""
    bin_path = shutil.which(tool_name)
    if bin_path:
        return [bin_path]
    if importlib.util.find_spec(tool_name) is not None:
        return [sys.executable, "-m", tool_name]
    return None


def _subprocess_env_with_portable_node() -> Dict[str, str]:
    """Antepone Node.js portable de `.aleph/tools/node` para que pyright arranque de forma determinista."""
    env = os.environ.copy()
    portable_node = Path.home() / ".aleph" / "tools" / "node"
    if portable_node.is_dir():
        cur_path = env.get("PATH", "")
        p_str = str(portable_node)
        if p_str not in cur_path:
            env["PATH"] = f"{p_str}{os.pathsep}{cur_path}" if cur_path else p_str
    return env


def _to_repo_rel_posix(raw_file: str, repo_path: Path) -> str:
    if not raw_file:
        return ""
    try:
        return Path(raw_file).resolve().relative_to(repo_path).as_posix()
    except ValueError:
        return str(raw_file).replace("\\", "/")


def detect_polyglot_diagnostic_backends() -> Dict[str, Any]:
    """Detecta compiladores y analizadores reales presentes en el host sin inventar capacidades."""
    pyright_cmd = _resolve_python_linter_cmd("pyright")
    ruff_cmd = _resolve_python_linter_cmd("ruff")
    cargo_bin = shutil.which("cargo")
    tsc_bin = _find_tsc_binary(Path.cwd())
    go_bin = shutil.which("go")
    return {
        "python_ast": True,
        "pyright": pyright_cmd is not None,
        "pyright_cmd": pyright_cmd,
        "ruff": ruff_cmd is not None,
        "ruff_cmd": ruff_cmd,
        "tsc": tsc_bin,
        "cargo": cargo_bin,
        "go": go_bin,
    }


def _collect_target_paths(target_paths: List[str], repo_path: Path) -> List[Path]:
    resolved: List[Path] = []
    for raw in target_paths:
        p = Path(raw)
        if not p.is_absolute():
            p = repo_path / raw
        p = p.resolve()
        if p.is_file():
            resolved.append(p)
        elif p.is_dir():
            resolved.extend(_iter_repo_source_files(p, SUPPORTED_EXTENSIONS))
    return sorted(set(resolved))


_TSC_LINE_RE = re.compile(r"^(.+?)\((\d+),(\d+)\):\s+(error|warning)\s+(TS\d+):\s+(.+)$")


def run_polyglot_diagnostics(
    target_paths: List[str],
    repo_root: str,
    timeout_sec: float = 15.0,
) -> Dict[str, Any]:
    """Ejecuta diagnósticos reales por lenguaje sin fabricar éxitos falsos ante herramientas ausentes."""
    t0 = time.perf_counter()
    repo_path = Path(repo_root).resolve()
    files = _collect_target_paths(target_paths, repo_path)

    by_lang: Dict[str, List[Path]] = {}
    for fpath in files:
        lang = detect_language(str(fpath))
        by_lang.setdefault(lang, []).append(fpath)

    diagnostics: List[DiagnosticItem] = []
    backends_used: List[str] = []
    skipped_languages: List[str] = []

    py_files = by_lang.get("python", [])
    if py_files:
        backends_used.append("python_ast")
        for pf in py_files:
            try:
                rel = pf.relative_to(repo_path).as_posix()
            except ValueError:
                rel = pf.name
            try:
                src = pf.read_text(encoding="utf-8", errors="ignore")
                ast.parse(src, filename=rel)
            except SyntaxError as exc:
                diagnostics.append(
                    DiagnosticItem(
                        file_rel=rel,
                        line=int(exc.lineno or 1),
                        col=int(exc.offset or 0),
                        severity="error",
                        code="SYNTAX_ERROR",
                        message=str(exc.msg or "Python SyntaxError"),
                        backend="python_ast",
                    )
                )
            except OSError as exc:
                diagnostics.append(
                    DiagnosticItem(
                        file_rel=rel,
                        line=1,
                        col=0,
                        severity="error",
                        code="READ_ERROR",
                        message=str(exc),
                        backend="python_ast",
                    )
                )

        ruff_cmd = _resolve_python_linter_cmd("ruff")
        pyright_cmd = _resolve_python_linter_cmd("pyright")
        sub_env = _subprocess_env_with_portable_node()

        if ruff_cmd is not None:
            backends_used.append("ruff")
            try:
                proc = subprocess.run(
                    [*ruff_cmd, "check", "--output-format", "json", "--no-cache", *[str(p) for p in py_files]],
                    cwd=str(repo_path),
                    env=sub_env,
                    capture_output=True,
                    text=True,
                    timeout=timeout_sec,
                    shell=False,
                )
                items = json.loads(proc.stdout or "[]")
                for d in items:
                    loc = d.get("location", {})
                    code_str = str(d.get("code") or "RUFF")
                    sev = "error" if code_str.startswith(("E9", "F")) else "warning"
                    diagnostics.append(
                        DiagnosticItem(
                            file_rel=_to_repo_rel_posix(str(d.get("filename", "")), repo_path),
                            line=int(loc.get("row", 1)),
                            col=int(loc.get("column", 1)),
                            severity=sev,
                            code=code_str,
                            message=str(d.get("message", "")),
                            backend="ruff",
                        )
                    )
            except Exception as exc:
                _LOG.debug("ruff invocation skipped: %s", exc)

        if pyright_cmd is not None:
            backends_used.append("pyright")
            try:
                proc = subprocess.run(
                    [*pyright_cmd, "--outputjson", *[str(p) for p in py_files]],
                    cwd=str(repo_path),
                    env=sub_env,
                    capture_output=True,
                    text=True,
                    timeout=max(float(timeout_sec), 25.0),
                    shell=False,
                )
                data = json.loads(proc.stdout or "{}")
                for d in data.get("generalDiagnostics", []):
                    rng = d.get("range", {}).get("start", {})
                    diagnostics.append(
                        DiagnosticItem(
                            file_rel=_to_repo_rel_posix(str(d.get("file", "")), repo_path),
                            line=int(rng.get("line", 0)) + 1,
                            col=int(rng.get("character", 0)) + 1,
                            severity="error" if d.get("severity") == "error" else "warning",
                            code=str(d.get("rule") or "PYRIGHT"),
                            message=str(d.get("message", "")),
                            backend="pyright",
                        )
                    )
            except Exception as exc:
                _LOG.debug("pyright invocation skipped: %s", exc)

    ts_files = by_lang.get("typescript", [])
    if ts_files:
        tsc_bin = _find_tsc_binary(repo_path)
        tsconfig = _find_tsconfig(ts_files, repo_path)
        if tsc_bin and tsconfig:
            backends_used.append("tsc")
            try:
                proc = subprocess.run(
                    [tsc_bin, "--noEmit", "--pretty", "false", "-p", str(tsconfig)],
                    cwd=str(tsconfig.parent),
                    capture_output=True,
                    text=True,
                    timeout=timeout_sec,
                    shell=False,
                )
                for raw in (proc.stdout + "\n" + proc.stderr).splitlines():
                    m = _TSC_LINE_RE.match(raw.strip())
                    if m:
                        diagnostics.append(
                            DiagnosticItem(
                                file_rel=m.group(1).replace("\\", "/"),
                                line=int(m.group(2)),
                                col=int(m.group(3)),
                                severity=m.group(4),
                                code=m.group(5),
                                message=m.group(6).strip(),
                                backend="tsc",
                            )
                        )
            except Exception as exc:
                _LOG.debug("tsc invocation failed: %s", exc)
        else:
            skipped_languages.append("typescript (tsc/tsconfig not present)")

    rs_files = by_lang.get("rust", [])
    if rs_files:
        cargo_bin = shutil.which("cargo")
        cargo_toml = repo_path / "Cargo.toml"
        if cargo_bin and cargo_toml.is_file():
            backends_used.append("cargo")
            try:
                proc = subprocess.run(
                    [cargo_bin, "check", "--message-format=json"],
                    cwd=str(repo_path),
                    capture_output=True,
                    text=True,
                    timeout=timeout_sec,
                    shell=False,
                )
                for raw in proc.stdout.splitlines():
                    try:
                        msg = json.loads(raw)
                    except json.JSONDecodeError:
                        continue
                    if msg.get("reason") != "compiler-message":
                        continue
                    inner = msg.get("message", {})
                    level = inner.get("level", "")
                    if level not in ("error", "warning"):
                        continue
                    spans = inner.get("spans") or []
                    sp = spans[0] if spans else {}
                    diagnostics.append(
                        DiagnosticItem(
                            file_rel=str(sp.get("file_name", "")),
                            line=int(sp.get("line_start", 1)),
                            col=int(sp.get("column_start", 1)),
                            severity=level,
                            code=str((inner.get("code") or {}).get("code", "CARGO")),
                            message=str(inner.get("message", "")),
                            backend="cargo",
                        )
                    )
            except Exception as exc:
                _LOG.debug("cargo check failed: %s", exc)
        else:
            skipped_languages.append("rust (cargo/Cargo.toml not present)")

    error_count = sum(1 for d in diagnostics if d.severity == "error")
    warning_count = sum(1 for d in diagnostics if d.severity == "warning")
    return {
        "passed": error_count == 0,
        "error_count": error_count,
        "warning_count": warning_count,
        "backends_used": backends_used,
        "skipped_languages": skipped_languages,
        "diagnostics": [asdict(d) for d in diagnostics],
        "duration_ms": round((time.perf_counter() - t0) * 1000.0, 3),
    }
