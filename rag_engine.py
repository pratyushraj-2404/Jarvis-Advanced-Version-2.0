"""
rag_engine.py — Local RAG Knowledge Base over a watched `knowledge/` folder.

Primary backend:
  - ChromaDB (`PersistentClient` stored locally in `./chroma_db`)
  - Local embeddings (`all-MiniLM-L6-v2` via `sentence-transformers`)

Automatic local fallback (when ChromaDB/sentence-transformers are not yet
installed, e.g. fresh Python 3.14 environments):
  - Pure SQLite + token TF-IDF cosine similarity index stored under
    `./chroma_db/fallback_index.sqlite`.

Supports `.pdf`, `.py`, `.md`, and `.txt` files, returns source filenames for
HUD display, and runs incremental mtime-based re-indexing.
"""
from __future__ import annotations

import hashlib
import math
import re
import sqlite3
import threading
import time
from collections import Counter
from pathlib import Path
from typing import Any, Callable, Optional


SUPPORTED_EXTS = frozenset({".pdf", ".py", ".md", ".txt"})
_TOKEN_RE = re.compile(r"[a-zA-Z0-9_]+")


def _default_base() -> Path:
    return Path(__file__).resolve().parent


def _extract_text(path: Path) -> str:
    ext = path.suffix.lower()
    if ext == ".pdf":
        # pdfplumber first, PyPDF2 fallback
        try:
            import pdfplumber  # type: ignore
            with pdfplumber.open(str(path)) as pdf:
                return "\n".join((p.extract_text() or "") for p in pdf.pages)
        except Exception:
            pass
        try:
            from PyPDF2 import PdfReader  # type: ignore
            reader = PdfReader(str(path))
            return "\n".join((p.extract_text() or "") for p in reader.pages)
        except Exception:
            return ""
    try:
        return path.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return ""


def _chunk_text(text: str, chunk_size: int = 750, overlap: int = 120) -> list[str]:
    clean = (text or "").strip()
    if not clean:
        return []
    if len(clean) <= chunk_size:
        return [clean]
    chunks: list[str] = []
    pos = 0
    step = max(100, chunk_size - overlap)
    while pos < len(clean):
        part = clean[pos:pos + chunk_size].strip()
        if part:
            chunks.append(part)
        pos += step
    return chunks


class _FallbackSQLiteIndex:
    """Zero-extra-dependency local vectorless TF-IDF cosine store inside ./chroma_db."""

    def __init__(self, db_path: Path):
        self.db_path = db_path
        self._lock = threading.RLock()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock, sqlite3.connect(str(self.db_path)) as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS chunks (
                    id TEXT PRIMARY KEY,
                    source TEXT NOT NULL,
                    rel_path TEXT NOT NULL,
                    mtime REAL NOT NULL,
                    chunk_text TEXT NOT NULL
                );
            """)
            conn.commit()

    def get_file_mtime(self, rel_path: str) -> Optional[float]:
        with self._lock, sqlite3.connect(str(self.db_path)) as conn:
            row = conn.execute("SELECT MAX(mtime) FROM chunks WHERE rel_path = ?", (rel_path,)).fetchone()
        return float(row[0]) if row and row[0] is not None else None

    def upsert_file(self, source: str, rel_path: str, mtime: float, chunks: list[str]) -> None:
        with self._lock, sqlite3.connect(str(self.db_path)) as conn:
            conn.execute("DELETE FROM chunks WHERE rel_path = ?", (rel_path,))
            for i, ch in enumerate(chunks):
                cid = hashlib.sha1(f"{rel_path}:{i}".encode("utf-8")).hexdigest()
                conn.execute(
                    "INSERT INTO chunks (id, source, rel_path, mtime, chunk_text) VALUES (?, ?, ?, ?, ?)",
                    (cid, source, rel_path, mtime, ch),
                )
            conn.commit()

    def count(self) -> int:
        with self._lock, sqlite3.connect(str(self.db_path)) as conn:
            row = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()
        return int(row[0]) if row else 0

    def query(self, query_text: str, top_k: int = 3) -> list[dict[str, Any]]:
        q_tokens = [t.lower() for t in _TOKEN_RE.findall(query_text) if len(t) > 1]
        if not q_tokens:
            return []
        with self._lock, sqlite3.connect(str(self.db_path)) as conn:
            rows = conn.execute("SELECT source, rel_path, chunk_text FROM chunks").fetchall()
        if not rows:
            return []

        docs_tokens = [[t.lower() for t in _TOKEN_RE.findall(r[2]) if len(t) > 1] for r in rows]
        n_docs = len(docs_tokens)
        df: Counter[str] = Counter()
        for dt in docs_tokens:
            for tok in set(dt):
                df[tok] += 1

        def _tfidf(tokens: list[str]) -> dict[str, float]:
            tf = Counter(tokens)
            vec = {}
            for tok, cnt in tf.items():
                idf = math.log((n_docs + 1) / (df.get(tok, 0) + 1)) + 1.0
                vec[tok] = (cnt / max(1, len(tokens))) * idf
            return vec

        q_vec = _tfidf(q_tokens)
        q_norm = math.sqrt(sum(v * v for v in q_vec.values())) or 1.0

        scored: list[tuple[float, str, str, str]] = []
        for (source, rel_path, chunk_text), dt in zip(rows, docs_tokens):
            d_vec = _tfidf(dt)
            dot = sum(qv * d_vec.get(tok, 0.0) for tok, qv in q_vec.items())
            if dot <= 0.0:
                continue
            d_norm = math.sqrt(sum(v * v for v in d_vec.values())) or 1.0
            score = dot / (q_norm * d_norm)
            scored.append((score, source, rel_path, chunk_text))

        scored.sort(key=lambda x: x[0], reverse=True)
        return [
            {
                "source": src,
                "path": rp,
                "chunk": txt,
                "score": round(sc, 4),
            }
            for sc, src, rp, txt in scored[:top_k]
        ]


class LocalRAGEngine:
    """Indexes local files in `knowledge/` using ChromaDB + MiniLM (or local fallback)."""

    def __init__(
        self,
        knowledge_dir: Optional[Path] = None,
        persist_dir: Optional[Path] = None,
        collection_name: str = "jarvis_knowledge",
        embedding_model: str = "all-MiniLM-L6-v2",
        on_log: Optional[Callable[[str, str], None]] = None,
    ):
        base = _default_base()
        self.knowledge_dir = Path(knowledge_dir) if knowledge_dir else base / "knowledge"
        self.persist_dir = Path(persist_dir) if persist_dir else base / "chroma_db"
        self.collection_name = collection_name
        self.embedding_model = embedding_model
        self._on_log = on_log

        self.knowledge_dir.mkdir(parents=True, exist_ok=True)
        self.persist_dir.mkdir(parents=True, exist_ok=True)
        self._ensure_starter_file()

        self._client = None
        self._collection = None
        self._embedder = None
        self._fallback: Optional[_FallbackSQLiteIndex] = None
        self._mtimes: dict[str, float] = {}
        self.backend = "uninitialized"
        self._stop = threading.Event()
        self._watcher: Optional[threading.Thread] = None

        self._init_backend()

    def _log(self, msg: str) -> None:
        if self._on_log:
            try:
                self._on_log("RAG", msg)
            except Exception:
                pass

    def _ensure_starter_file(self) -> None:
        starter = self.knowledge_dir / "welcome_notes.md"
        if not starter.exists():
            starter.write_text(
                "# Jarvis Advanced Local Knowledge Base\n\n"
                "Drop PDFs, Python scripts (`.py`), school notes (`.txt`), and Markdown (`.md`) "
                "files into `knowledge/`.\n\n"
                "Jarvis indexes them locally into `./chroma_db` using ChromaDB and "
                "`all-MiniLM-L6-v2` embeddings (no cloud upload, no mailbox required).\n\n"
                "Key shortcuts:\n"
                "- `Ctrl+Space` toggles the Glassmorphism E.V. Command Center Drawer.\n"
                "- `Ctrl+Shift+E` triggers the Smart Clipboard Helper.\n"
                "- `Esc` pressed twice within 1 second engages the Skydive kill switch.\n",
                encoding="utf-8",
            )

    def _init_backend(self) -> None:
        try:
            import chromadb  # type: ignore
            from chromadb.utils import embedding_functions  # type: ignore

            self._client = chromadb.PersistentClient(path=str(self.persist_dir))
            try:
                ef = embedding_functions.SentenceTransformerEmbeddingFunction(
                    model_name=self.embedding_model
                )
                self._embedder = ef
                self._collection = self._client.get_or_create_collection(
                    name=self.collection_name,
                    embedding_function=ef,
                )
                self.backend = f"chromadb+{self.embedding_model}"
            except Exception:
                self._collection = self._client.get_or_create_collection(name=self.collection_name)
                self.backend = "chromadb+default"
            self._log(f"Initialized local RAG backend: {self.backend}")
            return
        except Exception:
            pass

        self._fallback = _FallbackSQLiteIndex(self.persist_dir / "fallback_index.sqlite")
        self.backend = "local-sqlite-tfidf"
        self._log("ChromaDB/sentence-transformers not installed; using local-sqlite-tfidf fallback.")

    def index_folder(self, force: bool = False) -> dict[str, Any]:
        """Scan `knowledge/` and index new or modified files."""
        indexed_files = 0
        total_chunks = 0
        for path in sorted(self.knowledge_dir.rglob("*")):
            if not path.is_file() or path.suffix.lower() not in SUPPORTED_EXTS:
                continue
            rel = str(path.relative_to(self.knowledge_dir)).replace("\\", "/")
            mtime = path.stat().st_mtime

            if not force:
                if self._fallback is not None:
                    prev = self._fallback.get_file_mtime(rel)
                    if prev is not None and abs(prev - mtime) < 1e-3:
                        continue
                elif self._mtimes.get(rel) == mtime:
                    continue

            text = _extract_text(path)
            chunks = _chunk_text(text)
            if not chunks:
                continue

            if self._fallback is not None:
                self._fallback.upsert_file(path.name, rel, mtime, chunks)
            elif self._collection is not None:
                ids = [hashlib.sha1(f"{rel}:{i}".encode("utf-8")).hexdigest() for i in range(len(chunks))]
                metas = [{"source": path.name, "rel_path": rel, "mtime": mtime, "chunk_index": i} for i in range(len(chunks))]
                self._collection.upsert(ids=ids, documents=chunks, metadatas=metas)

            self._mtimes[rel] = mtime
            indexed_files += 1
            total_chunks += len(chunks)

        chunk_count = self._fallback.count() if self._fallback is not None else (
            self._collection.count() if self._collection is not None else 0
        )
        return {
            "backend": self.backend,
            "files_updated": indexed_files,
            "chunks_added": total_chunks,
            "total_chunks": chunk_count,
        }

    def query(self, question: str, top_k: int = 3) -> list[dict[str, Any]]:
        """Query local indexed files and return source filenames + snippets."""
        q = (question or "").strip()
        if not q:
            return []
        if self._fallback is not None:
            return self._fallback.query(q, top_k=top_k)
        if self._collection is None:
            return []
        try:
            res = self._collection.query(query_texts=[q], n_results=top_k)
            docs = (res.get("documents") or [[]])[0]
            metas = (res.get("metadatas") or [[]])[0]
            dists = (res.get("distances") or [[]])[0]
            hits: list[dict[str, Any]] = []
            for doc, meta, dist in zip(docs, metas, dists):
                m = meta or {}
                hits.append({
                    "source": str(m.get("source", "unknown")),
                    "path": str(m.get("rel_path", "")),
                    "chunk": str(doc),
                    "score": round(max(0.0, 1.0 - float(dist)), 4) if dist is not None else 0.0,
                })
            return hits
        except Exception as e:
            self._log(f"Query error: {e}")
            return []

    def start_watcher(self, interval_s: float = 10.0) -> None:
        if self._watcher is not None and self._watcher.is_alive():
            return
        self._stop.clear()

        def _watch():
            while not self._stop.is_set():
                try:
                    self.index_folder(force=False)
                except Exception:
                    pass
                self._stop.wait(interval_s)

        self._watcher = threading.Thread(target=_watch, name="ev-rag-watcher", daemon=True)
        self._watcher.start()

    def stop_watcher(self) -> None:
        self._stop.set()
        if self._watcher is not None and self._watcher.is_alive():
            self._watcher.join(timeout=1.0)
        self._watcher = None
