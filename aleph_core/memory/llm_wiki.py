"""Wiki viva compilada estilo Karpathy compatible 100% con Obsidian, JSON Canvas 1.0, linter, BM25 y defuddle + AegisShield."""
from __future__ import annotations

import datetime as _dt
import hashlib
from html.parser import HTMLParser
import ipaddress
import json
import logging
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unicodedata
from typing import Any, Dict, List, Optional, Set, Tuple
import urllib.parse
import urllib.request

import yaml

_LOG = logging.getLogger(__name__)

VALID_KINDS: Tuple[str, ...] = ("entities", "concepts", "decisions")
_STOPWORDS = frozenset({
    "el", "la", "los", "las", "de", "del", "en", "y", "o", "un", "una", "con", "por", "para", "que",
    "the", "and", "or", "for", "with", "from", "that", "this", "into", "about", "are", "was", "is",
})
_FENCED_CODE_RE = re.compile(r"```.*?```", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
_WIKILINK_RE = re.compile(r"(?<!!)\[\[([^\[\]\n]+)\]\]")


class WikiIntegrityError(RuntimeError):
    """Error lanzado ante violación criptográfica de integridad en raw/ o esquema inválido de bóveda."""


def _utc_now_iso() -> str:
    return _dt.datetime.now(_dt.timezone.utc).isoformat()


def _slugify(text: str) -> str:
    norm = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-z0-9]+", "-", norm.lower()).strip("-")
    return slug or "untitled"


def _atomic_write_bytes(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    with open(tmp, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, target)


def _atomic_write_text(target: Path, text: str) -> None:
    _atomic_write_bytes(target, text.encode("utf-8"))


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _extract_wikilinks(markdown_text: str) -> List[str]:
    """Extrae destinos únicos de [[wikilinks]] ignorando bloques cercados y código inline."""
    cleaned = _FENCED_CODE_RE.sub("", str(markdown_text or ""))
    cleaned = _INLINE_CODE_RE.sub("", cleaned)
    seen: Set[str] = set()
    ordered: List[str] = []
    for raw_inner in _WIKILINK_RE.findall(cleaned):
        base = raw_inner.split("|", 1)[0].split("#", 1)[0].strip()
        if not base:
            continue
        target_slug = _slugify(base.rsplit("/", 1)[-1])
        if target_slug in ("index", "log", "untitled"):
            continue
        if target_slug not in seen:
            seen.add(target_slug)
            ordered.append(target_slug)
    return ordered


def _parse_frontmatter(text: str) -> Tuple[Dict[str, Any], str]:
    if text.startswith("---\n") or text.startswith("---\r\n"):
        lines = text.splitlines(keepends=True)
        for idx in range(1, len(lines)):
            if lines[idx].strip() == "---":
                fm_raw = "".join(lines[1:idx])
                body = "".join(lines[idx + 1 :])
                loaded = yaml.safe_load(fm_raw)
                return (loaded if isinstance(loaded, dict) else {}), body
    return {}, text


def _render_frontmatter(meta: Dict[str, Any], body: str) -> str:
    dumped = yaml.safe_dump(meta, sort_keys=False, allow_unicode=True, default_flow_style=False).strip()
    body_clean = body.lstrip("\r\n")
    return f"---\n{dumped}\n---\n\n{body_clean}"


class _CleanMarkdownHTMLParser(HTMLParser):
    """Fallback HTML->Markdown determinista que elimina navegación, scripts, estilos y footer."""

    _SKIP_TAGS = frozenset({"script", "style", "noscript", "nav", "footer", "aside", "iframe", "svg"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._chunks: List[str] = []
        self._in_pre = False

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        _ = attrs
        t = tag.lower()
        if t in self._SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return
        if t in ("h1", "h2", "h3"):
            self._chunks.append(f"\n{'#' * int(t[1])} ")
        elif t == "p":
            self._chunks.append("\n\n")
        elif t == "li":
            self._chunks.append("\n- ")
        elif t == "pre":
            self._in_pre = True
            self._chunks.append("\n```\n")
        elif t == "code" and not self._in_pre:
            self._chunks.append("`")
        elif t == "br":
            self._chunks.append("\n")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in self._SKIP_TAGS:
            if self._skip_depth > 0:
                self._skip_depth -= 1
            return
        if self._skip_depth > 0:
            return
        if t == "pre":
            self._in_pre = False
            self._chunks.append("\n```\n")
        elif t == "code" and not self._in_pre:
            self._chunks.append("`")
        elif t in ("h1", "h2", "h3", "p"):
            self._chunks.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        if self._in_pre:
            self._chunks.append(data)
        else:
            collapsed = re.sub(r"[ \t\r\n]+", " ", data)
            if collapsed:
                self._chunks.append(collapsed)

    def to_markdown(self) -> str:
        raw = "".join(self._chunks)
        lines = [line.strip() for line in raw.splitlines()]
        out = "\n".join(lines)
        return re.sub(r"\n{3,}", "\n\n", out).strip()


def _find_defuddle_bin() -> Optional[str]:
    node_dir = Path.home() / ".aleph" / "tools" / "node"
    for cand in (node_dir / "defuddle.cmd", node_dir / "defuddle"):
        if cand.is_file():
            return str(cand)
    return shutil.which("defuddle")


def _validate_safe_http_url(url: str) -> None:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in ("http", "https"):
        raise WikiIntegrityError(f"Unsupported URL scheme: {parsed.scheme}")
    host = (parsed.hostname or "").strip().lower()
    if not host or host in ("metadata.google.internal", "metadata"):
        raise WikiIntegrityError(f"Blocked SSRF metadata hostname: {host}")
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_link_local or ip.is_loopback or ip.is_private or ip.is_unspecified:
            raise WikiIntegrityError(f"Blocked non-public IP for SSRF protection: {host}")
    except ValueError:
        pass


class CompiledLLMWiki:
    """Bóveda compilada estilo Karpathy compatible con Obsidian, JSON Canvas 1.0 y AegisShield."""

    def __init__(self, vault_root: str):
        self.vault_root = Path(vault_root).resolve()

    def _wiki_pages(self) -> List[Tuple[str, str, Path, Dict[str, Any], str]]:
        pages: List[Tuple[str, str, Path, Dict[str, Any], str]] = []
        for kind in VALID_KINDS:
            kdir = self.vault_root / "wiki" / kind
            if not kdir.is_dir():
                continue
            for md_file in sorted(kdir.glob("*.md")):
                text = md_file.read_text(encoding="utf-8")
                meta, body = _parse_frontmatter(text)
                slug = str(meta.get("slug") or md_file.stem)
                pages.append((kind, slug, md_file, meta, body))
        return pages

    def _find_page_by_slug(self, slug: str) -> Optional[Tuple[str, Path, Dict[str, Any], str]]:
        norm = _slugify(slug)
        for kind, pg_slug, path, meta, body in self._wiki_pages():
            if pg_slug == norm or path.stem == norm:
                return (kind, path, meta, body)
        return None

    def init_vault(self, root_dir: Optional[str] = None) -> Dict[str, Any]:
        """Inicializa idempotente la estructura Obsidian raw/ + wiki/ + CONTEXT.md + .out-of-scope/."""
        if root_dir is not None:
            self.vault_root = Path(root_dir).resolve()
        created: List[str] = []
        for rel in ("raw", "wiki", "wiki/entities", "wiki/concepts", "wiki/decisions", ".out-of-scope"):
            target = self.vault_root / rel
            if not target.exists():
                target.mkdir(parents=True, exist_ok=True)
                created.append(rel)
            else:
                target.mkdir(parents=True, exist_ok=True)

        index_path = self.vault_root / "wiki" / "index.md"
        if not index_path.exists():
            _atomic_write_text(index_path, "# Wiki Index\n\n_Bóveda inicializada._\n")

        log_path = self.vault_root / "wiki" / "log.md"
        if not log_path.exists():
            _atomic_write_text(log_path, "# Wiki Append-Only Log\n\n")

        ctx_path = self.vault_root / "CONTEXT.md"
        if not ctx_path.exists():
            _atomic_write_text(
                ctx_path,
                "# Domain Context Glossary\n\n"
                "- **raw/**: Fuentes inmutables verificadas por SHA-256.\n"
                "- **wiki/**: Conocimiento compilado en Markdown con [[wikilinks]].\n",
            )

        oos_path = self.vault_root / ".out-of-scope" / "README.md"
        if not oos_path.exists():
            _atomic_write_text(
                oos_path,
                "# Out-of-Scope Decisions\n\n"
                "- Mutación directa de archivos en `raw/` tras ingesta SHA-256.\n",
            )

        return {"vault_root": str(self.vault_root), "created_dirs": created, "initialized": True}

    def _rebuild_index(self) -> None:
        pages = self._wiki_pages()
        by_kind: Dict[str, List[Tuple[str, Dict[str, Any], str]]] = {k: [] for k in VALID_KINDS}
        for kind, slug, _path, meta, body in pages:
            by_kind[kind].append((slug, meta, body))

        lines = ["# Wiki Master Index", "", f"_Actualizado UTC: {_utc_now_iso()}_", ""]
        for kind in VALID_KINDS:
            lines.append(f"## {kind.capitalize()}")
            items = sorted(by_kind[kind], key=lambda item: item[0])
            if not items:
                lines.append("- _(sin páginas)_")
            for slug, meta, body in items:
                title = str(meta.get("title") or slug)
                flagged = " [DISPUTED]" if meta.get("contradiction_flagged") else ""
                sup = " [SUPERSEDED]" if meta.get("status") == "superseded" else ""
                summary_line = ""
                for bline in body.splitlines():
                    s = bline.strip()
                    if s and not s.startswith("#") and not s.startswith("- "):
                        summary_line = s[:120]
                        break
                lines.append(f"- [[{slug}|{title}]]{flagged}{sup}: {summary_line or title}")
            lines.append("")

        _atomic_write_text(self.vault_root / "wiki" / "index.md", "\n".join(lines).rstrip() + "\n")

    def _append_log(self, entry: str) -> None:
        log_path = self.vault_root / "wiki" / "log.md"
        existing = log_path.read_text(encoding="utf-8") if log_path.exists() else "# Wiki Append-Only Log\n\n"
        _atomic_write_text(log_path, existing.rstrip("\n") + "\n" + entry.rstrip("\n") + "\n")

    def ingest_source(
        self,
        source_path: str,
        title: str,
        summary: str,
        kind: str = "concepts",
        entities: Optional[List[str]] = None,
        concepts: Optional[List[str]] = None,
        claims: Optional[List[str]] = None,
        tags: Optional[List[str]] = None,
        supersedes: Optional[str] = None,
        contradicts: Optional[List[str]] = None,
        extra_body: str = "",
    ) -> Dict[str, Any]:
        """Ingesta inmutable en raw/ por SHA-256, compila wiki/<kind>/<slug>.md y cruza contradicciones."""
        if kind not in VALID_KINDS:
            raise ValueError(f"Invalid kind '{kind}'; expected one of {VALID_KINDS}")
        src = Path(source_path)
        if not src.is_file():
            raise FileNotFoundError(f"Source file not found: {source_path}")

        self.init_vault()
        raw_bytes = src.read_bytes()
        sha256 = _sha256_bytes(raw_bytes)
        stem_slug = _slugify(src.stem)
        ext = src.suffix or ".md"

        raw_rel_path = f"raw/{stem_slug}_{sha256[:8]}{ext}"
        raw_target = self.vault_root / raw_rel_path
        if raw_target.exists():
            if _sha256_bytes(raw_target.read_bytes()) != sha256:
                raw_rel_path = f"raw/{stem_slug}_{sha256[:16]}{ext}"
                raw_target = self.vault_root / raw_rel_path
                if raw_target.exists() and _sha256_bytes(raw_target.read_bytes()) != sha256:
                    raw_rel_path = f"raw/{stem_slug}_{sha256}{ext}"
                    raw_target = self.vault_root / raw_rel_path
        if not raw_target.exists():
            _atomic_write_bytes(raw_target, raw_bytes)

        slug = _slugify(title)
        contra_list = [_slugify(c) for c in (contradicts or []) if str(c).strip()]
        contra_flagged = len(contra_list) > 0
        now_iso = _utc_now_iso()

        meta: Dict[str, Any] = {
            "title": str(title).strip(),
            "slug": slug,
            "kind": kind,
            "source_raw": raw_rel_path,
            "source_sha256": sha256,
            "updated_at": now_iso,
            "tags": [str(t).strip() for t in (tags or []) if str(t).strip()],
            "status": "disputed" if contra_flagged else "active",
            "contradiction_flagged": contra_flagged,
            "supersedes": _slugify(supersedes) if supersedes else None,
            "contradicts": contra_list,
        }

        body_parts: List[str] = [f"# {meta['title']}", "", summary.strip(), ""]
        if claims:
            body_parts.append("## Afirmaciones Verificadas")
            for cl in claims:
                body_parts.append(f"- {str(cl).strip()}")
            body_parts.append("")

        conn_links: List[str] = []
        for item in (entities or []):
            conn_links.append(f"- Entidad: [[{_slugify(item)}]]")
        for item in (concepts or []):
            conn_links.append(f"- Concepto: [[{_slugify(item)}]]")
        if conn_links:
            body_parts.append("## Conexiones")
            body_parts.extend(conn_links)
            body_parts.append("")

        if contra_flagged:
            body_parts.append("## Contradicciones Detectadas")
            for c_slug in contra_list:
                body_parts.append(f"- Contradice a [[{c_slug}]] (fuente SHA-256: `{sha256[:12]}`).")
            body_parts.append("")

        if supersedes:
            sup_slug = _slugify(supersedes)
            body_parts.append(f"Reemplaza a [[{sup_slug}]].")
            body_parts.append("")

        if extra_body.strip():
            body_parts.append(extra_body.strip())
            body_parts.append("")

        wiki_path = self.vault_root / "wiki" / kind / f"{slug}.md"
        _atomic_write_text(wiki_path, _render_frontmatter(meta, "\n".join(body_parts)))

        for c_slug in contra_list:
            found = self._find_page_by_slug(c_slug)
            if found is None:
                continue
            _, target_path, target_meta, target_body = found
            existing_c = [_slugify(x) for x in (target_meta.get("contradicts") or [])]
            if slug not in existing_c:
                existing_c.append(slug)
            target_meta["contradicts"] = existing_c
            target_meta["contradiction_flagged"] = True
            target_meta["status"] = "disputed"
            target_meta["updated_at"] = now_iso
            note = f"- Contradicción cruzada reportada por [[{slug}]] (SHA-256: `{sha256[:12]}`)."
            if "## Contradicciones Detectadas" not in target_body:
                target_body = target_body.rstrip() + "\n\n## Contradicciones Detectadas\n" + note + "\n"
            elif note not in target_body:
                target_body = target_body.rstrip() + "\n" + note + "\n"
            _atomic_write_text(target_path, _render_frontmatter(target_meta, target_body))

        if supersedes:
            sup_found = self._find_page_by_slug(supersedes)
            if sup_found is not None:
                _, sup_path, sup_meta, sup_body = sup_found
                sup_meta["status"] = "superseded"
                sup_meta["updated_at"] = now_iso
                sup_note = f"\n> Superseded by [[{slug}]]\n"
                if f"[[{slug}]]" not in sup_body:
                    sup_body = sup_body.rstrip() + sup_note
                _atomic_write_text(sup_path, _render_frontmatter(sup_meta, sup_body))

        self._rebuild_index()
        self._append_log(
            f"- {now_iso} | INGEST | [[{slug}]] | raw={raw_rel_path} | sha256={sha256[:12]} | contradicts={contra_list}"
        )
        return {
            "slug": slug,
            "wiki_path": str(wiki_path),
            "raw_path": str(raw_target),
            "source_sha256": sha256,
            "contradiction_flagged": contra_flagged,
            "index_updated": True,
        }

    def lint_vault(self) -> Dict[str, Any]:
        """Audita integridad criptográfica raw/, wikilinks rotos, huérfanas, contradicciones e índice."""
        pages = self._wiki_pages()
        all_slugs = {slug for _k, slug, _p, _m, _b in pages}
        inbound_counts: Dict[str, int] = {slug: 0 for slug in all_slugs}

        raw_verified = 0
        raw_errors: List[Dict[str, str]] = []
        broken_links: List[Dict[str, str]] = []
        contradictions: List[Dict[str, Any]] = []

        for _kind, slug, _path, meta, body in pages:
            src_raw = str(meta.get("source_raw") or "")
            expected_sha = str(meta.get("source_sha256") or "")
            raw_abs = (self.vault_root / src_raw).resolve() if src_raw else None
            if not src_raw or raw_abs is None or not raw_abs.is_file():
                raw_errors.append({"slug": slug, "source_raw": src_raw, "reason": "RAW_SOURCE_MISSING"})
            elif _sha256_bytes(raw_abs.read_bytes()) != expected_sha:
                raw_errors.append({"slug": slug, "source_raw": src_raw, "reason": "RAW_SHA256_MISMATCH"})
            else:
                raw_verified += 1

            for target in _extract_wikilinks(body):
                if target in all_slugs:
                    if target != slug:
                        inbound_counts[target] += 1
                else:
                    broken_links.append({"from": slug, "target": target})

            if meta.get("contradiction_flagged") or meta.get("contradicts"):
                contradictions.append({
                    "slug": slug,
                    "contradicts": list(meta.get("contradicts") or []),
                    "status": str(meta.get("status") or "disputed"),
                })

        orphan_pages = sorted(s for s, cnt in inbound_counts.items() if cnt == 0)
        index_path = self.vault_root / "wiki" / "index.md"
        index_links = set(_extract_wikilinks(index_path.read_text(encoding="utf-8"))) if index_path.is_file() else set()
        missing_from_index = sorted(all_slugs - index_links)
        stale_pages = sorted({err["slug"] for err in raw_errors})

        health = max(
            0.0,
            round(
                100.0
                - 20.0 * len(raw_errors)
                - 8.0 * len(broken_links)
                - 10.0 * len(contradictions)
                - 4.0 * len(orphan_pages)
                - 5.0 * len(missing_from_index),
                2,
            ),
        )
        return {
            "total_pages": len(pages),
            "raw_sources_verified": raw_verified,
            "raw_integrity_errors": raw_errors,
            "stale_pages": stale_pages,
            "broken_wikilinks": broken_links,
            "orphan_pages": orphan_pages,
            "flagged_contradictions": contradictions,
            "missing_from_index": missing_from_index,
            "health_score": health,
        }

    def export_architecture_canvas(self, output_path: str) -> Dict[str, Any]:
        """Exporta el grafo de conocimiento wiki/ a JSON Canvas 1.0 sin nodos solapados."""
        pages = self._wiki_pages()
        col_x = {"entities": 0, "concepts": 440, "decisions": 880}
        kind_color = {"entities": "4", "concepts": "5", "decisions": "2"}

        nodes: List[Dict[str, Any]] = []
        node_by_slug: Dict[str, str] = {}
        by_kind: Dict[str, List[Tuple[str, Path, Dict[str, Any], str]]] = {k: [] for k in VALID_KINDS}
        for kind, slug, path, meta, body in pages:
            by_kind[kind].append((slug, path, meta, body))

        for kind in VALID_KINDS:
            items = sorted(by_kind[kind], key=lambda item: item[0])
            for idx, (slug, path, meta, _body) in enumerate(items):
                node_id = "node-" + hashlib.sha256(f"{kind}:{slug}".encode("utf-8")).hexdigest()[:8]
                node_by_slug[slug] = node_id
                rel_file = path.relative_to(self.vault_root).as_posix()
                nodes.append({
                    "id": node_id,
                    "type": "file",
                    "file": rel_file,
                    "x": col_x[kind],
                    "y": idx * 240,
                    "width": 360,
                    "height": 180,
                    "color": "1" if meta.get("contradiction_flagged") else kind_color[kind],
                })

        edges: List[Dict[str, Any]] = []
        seen_edges: Set[Tuple[str, str, str]] = set()
        for _kind, slug, _path, meta, body in pages:
            src_id = node_by_slug.get(slug)
            if not src_id:
                continue
            contra_targets = {_slugify(c) for c in (meta.get("contradicts") or [])}
            all_targets = list(dict.fromkeys(_extract_wikilinks(body) + sorted(contra_targets)))
            for dst_slug in all_targets:
                dst_id = node_by_slug.get(dst_slug)
                if not dst_id or dst_id == src_id:
                    continue
                is_contra = dst_slug in contra_targets
                label = "contradicts" if is_contra else "links"
                ekey = (src_id, dst_id, label)
                if ekey in seen_edges:
                    continue
                seen_edges.add(ekey)
                edge_obj: Dict[str, Any] = {
                    "id": "edge-" + hashlib.sha256(f"{src_id}:{dst_id}:{label}".encode("utf-8")).hexdigest()[:8],
                    "fromNode": src_id,
                    "fromSide": "right",
                    "toNode": dst_id,
                    "toSide": "left",
                    "label": label,
                }
                if is_contra:
                    edge_obj["color"] = "1"
                edges.append(edge_obj)

        canvas_bytes = json.dumps({"nodes": nodes, "edges": edges}, indent=2, ensure_ascii=False).encode("utf-8")
        out = Path(output_path).resolve()
        _atomic_write_bytes(out, canvas_bytes)
        return {
            "output_path": str(out),
            "node_count": len(nodes),
            "edge_count": len(edges),
            "sha256": _sha256_bytes(canvas_bytes),
        }

    def query_wiki(self, query: str, limit: int = 5) -> List[Dict[str, Any]]:
        """Búsqueda ponderada tipo BM25 sobre title, tags y body de la bóveda wiki/."""
        raw_tokens = re.findall(r"[0-9a-zA-ZÀ-ÿ_]{2,}", str(query or "").lower())
        q_tokens = [t for t in dict.fromkeys(raw_tokens) if t not in _STOPWORDS]
        if not q_tokens:
            q_tokens = raw_tokens[:6]
        if not q_tokens:
            return []

        pages = self._wiki_pages()
        if not pages:
            return []

        docs_data: List[Dict[str, Any]] = []
        df: Dict[str, int] = {t: 0 for t in q_tokens}
        total_len = 0
        for kind, slug, path, meta, body in pages:
            title_t = str(meta.get("title") or "").lower()
            tags_t = " ".join(str(t) for t in (meta.get("tags") or [])).lower()
            body_t = body.lower()
            doc_len = max(1, len(re.findall(r"\w+", body_t)))
            total_len += doc_len
            combined = f"{title_t} {tags_t} {body_t}"
            for tok in q_tokens:
                if tok in combined:
                    df[tok] += 1
            docs_data.append({
                "kind": kind,
                "slug": slug,
                "path": str(path),
                "meta": meta,
                "title_t": title_t,
                "tags_t": tags_t,
                "body": body,
                "body_t": body_t,
                "doc_len": doc_len,
            })

        n_docs = len(docs_data)
        avgdl = max(1.0, total_len / n_docs)
        k1, b = 1.2, 0.75
        scored: List[Dict[str, Any]] = []
        for doc in docs_data:
            score = 0.0
            for tok in q_tokens:
                tf = (
                    3.0 * doc["title_t"].count(tok)
                    + 2.0 * doc["tags_t"].count(tok)
                    + 1.0 * doc["body_t"].count(tok)
                )
                if tf <= 0.0:
                    continue
                idf = math.log(1.0 + (n_docs - df[tok] + 0.5) / (df[tok] + 0.5))
                denom = tf + k1 * (1.0 - b + b * (doc["doc_len"] / avgdl))
                score += idf * ((tf * (k1 + 1.0)) / max(1e-9, denom))
            if score > 0.0:
                snippet = " ".join(
                    ln.strip() for ln in doc["body"].splitlines() if ln.strip() and not ln.strip().startswith("#")
                )[:180]
                scored.append({
                    "slug": doc["slug"],
                    "wikilink": f"[[{doc['slug']}]]",
                    "path": doc["path"],
                    "kind": doc["kind"],
                    "score": round(score, 4),
                    "contradiction_flagged": bool(doc["meta"].get("contradiction_flagged")),
                    "snippet": snippet,
                })

        scored.sort(key=lambda r: (-r["score"], r["slug"]))
        return scored[: max(1, int(limit))]

    def extract_clean_markdown(self, html_or_url: str, timeout_sec: float = 15.0) -> Dict[str, Any]:
        """Extrae Markdown limpio vía defuddle CLI (fallback HTMLParser) e inspecciona con AegisShield."""
        raw_input = str(html_or_url or "").strip()
        if not raw_input:
            raise ValueError("html_or_url cannot be empty")

        is_url = raw_input.startswith("http://") or raw_input.startswith("https://")
        temp_file: Optional[Path] = None
        source_target = raw_input
        chars_before = len(raw_input)
        raw_html = raw_input

        try:
            if is_url:
                _validate_safe_http_url(raw_input)
                req = urllib.request.Request(raw_input, headers={"User-Agent": "ElAleph-WikiExtractor/1.0"})
                with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                    raw_html = resp.read().decode("utf-8", errors="replace")
                chars_before = len(raw_html)
                fd, tmp_name = tempfile.mkstemp(prefix="aleph_web_", suffix=".html")
                os.close(fd)
                temp_file = Path(tmp_name)
                temp_file.write_text(raw_html, encoding="utf-8")
                source_target = str(temp_file)
            elif "<" not in raw_input and Path(raw_input).is_file():
                raw_html = Path(raw_input).read_text(encoding="utf-8", errors="replace")
                chars_before = len(raw_html)
                source_target = str(Path(raw_input).resolve())
            else:
                fd, tmp_name = tempfile.mkstemp(prefix="aleph_web_", suffix=".html")
                os.close(fd)
                temp_file = Path(tmp_name)
                temp_file.write_text(raw_html, encoding="utf-8")
                source_target = str(temp_file)

            markdown = ""
            backend = "python_html_cleaner"
            defuddle_bin = _find_defuddle_bin()
            if defuddle_bin is not None:
                env = dict(os.environ)
                node_dir = str(Path(defuddle_bin).parent)
                env["PATH"] = node_dir + os.pathsep + env.get("PATH", "")
                try:
                    proc = subprocess.run(
                        [defuddle_bin, "parse", source_target, "--md"],
                        env=env,
                        capture_output=True,
                        text=True,
                        timeout=timeout_sec,
                    )
                    if proc.returncode == 0 and proc.stdout.strip():
                        markdown = proc.stdout.strip()
                        backend = "defuddle"
                except (subprocess.SubprocessError, OSError) as exc:
                    _LOG.debug("defuddle invocation failed, using fallback cleaner: %s", exc)

            if not markdown:
                parser = _CleanMarkdownHTMLParser()
                parser.feed(raw_html)
                parser.close()
                markdown = parser.to_markdown()
                backend = "python_html_cleaner"
        finally:
            if temp_file is not None and temp_file.exists():
                try:
                    temp_file.unlink()
                except OSError as exc:
                    _LOG.debug("Failed deleting temp html file %s: %s", temp_file, exc)

        chars_after = len(markdown)
        reduction_pct = round(((chars_before - chars_after) / max(1, chars_before)) * 100.0, 2)

        from aleph_core.security.aegis_shield import AegisShield

        report = AegisShield.scan_text(markdown)
        findings = [f"{f.rule_id}:{f.category}" for f in report.findings]
        return {
            "markdown": markdown,
            "chars_before": chars_before,
            "chars_after": chars_after,
            "reduction_pct": reduction_pct,
            "backend": backend,
            "aegis_flagged": not report.safe,
            "aegis_findings": findings,
        }
