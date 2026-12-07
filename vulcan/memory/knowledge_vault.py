"""Read-only knowledge source: the user's personal Obsidian vault, indexed in ChromaDB.

This is not Vulcan's own memory vault (config.obsidian.vault_path, which Vulcan writes to).
The personal vault is only ever opened for reading: nothing here writes, moves or deletes a
file in it. The index lives in Chroma's own folder.
"""

import os
import threading
from dataclasses import dataclass

from vulcan.services.chroma import IChromaService
from vulcan.utils.logging import get_logger

COLLECTION_NAME = "vulcan_knowledge_vault"
# Folders that are never read: Obsidian settings, git data and Obsidian's trash (and any other
# hidden folder).
SKIPPED_DIRS = {".obsidian", ".git", ".trash"}
# Chunks are kept short because every prompt token costs time on CPU.
MAX_CHUNK_CHARS = 500
MAX_SNIPPETS = 3
# Cosine similarity a chunk needs to be put in the prompt. Below it, nothing is added.
# Measured on a real vault: small talk and general questions scored 0.33 or less, questions
# about the notes 0.36 and up.
MIN_SIMILARITY = 0.35
# How often a running server looks for notes edited, added or deleted since the last pass.
# A pass with nothing changed only lists the vault's files (milliseconds); changed notes are
# re-embedded, which costs some CPU.
REFRESH_SECONDS = 60.0


@dataclass
class VaultSnippet:
    """One chunk of a note that matched a query."""

    path: str  # relative to the vault, with forward slashes
    title: str
    text: str
    similarity: float


def _strip_frontmatter(text: str) -> str:
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            return text[end + 4 :].lstrip("\n")
    return text


def chunk_note(text: str, max_chars: int = MAX_CHUNK_CHARS) -> list[str]:
    """Splits a note into chunks of at most max_chars, on blank lines where possible."""
    chunks: list[str] = []
    current = ""
    for paragraph in _strip_frontmatter(text).split("\n\n"):
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        while len(paragraph) > max_chars:
            if current:
                chunks.append(current)
                current = ""
            chunks.append(paragraph[:max_chars])
            paragraph = paragraph[max_chars:].strip()
        if not paragraph:
            continue
        if current and len(current) + 2 + len(paragraph) > max_chars:
            chunks.append(current)
            current = paragraph
        else:
            current = f"{current}\n\n{paragraph}" if current else paragraph
    if current:
        chunks.append(current)
    return chunks


class KnowledgeVault:
    """Indexes a personal Obsidian vault (read-only) and finds the chunks relevant to a query."""

    def __init__(self, vault_path: str, chroma_service: IChromaService):
        self.vault_path = os.path.abspath(os.path.expanduser(vault_path))
        self.chroma_service = chroma_service
        self.logger = get_logger("knowledge_vault")
        self._stop = threading.Event()
        self._first_pass_done = threading.Event()
        self._thread: threading.Thread | None = None

    def _notes(self) -> dict[str, tuple[str, int]]:
        """Markdown notes in the vault: relative path -> (absolute path, modified time in ns)."""
        notes: dict[str, tuple[str, int]] = {}
        for root, dirs, files in os.walk(self.vault_path):
            dirs[:] = [d for d in dirs if d not in SKIPPED_DIRS and not d.startswith(".")]
            for name in files:
                if not name.lower().endswith(".md"):
                    continue
                full = os.path.join(root, name)
                rel = os.path.relpath(full, self.vault_path).replace(os.sep, "/")
                try:
                    notes[rel] = (full, os.stat(full).st_mtime_ns)
                except OSError:
                    continue
        return notes

    def build_index(self) -> int:
        """Brings the index up to date with the vault. Returns how many notes were (re)indexed.

        Notes whose modified time hasn't changed are skipped; deleted notes leave the index.
        """
        col = self.chroma_service.get_collection(COLLECTION_NAME)
        if col is None:
            return 0

        indexed: dict[str, int] = {}
        existing = col.get(include=["metadatas"])
        for meta in existing.get("metadatas") or []:
            if meta and "path" in meta:
                indexed[str(meta["path"])] = int(meta.get("mtime_ns", 0))

        notes = self._notes()
        for rel in indexed.keys() - notes.keys():
            col.delete(where={"path": rel})

        count = 0
        for rel, (full, mtime) in notes.items():
            if self._stop.is_set():
                break
            if indexed.get(rel) == mtime:
                continue
            try:
                with open(full, encoding="utf-8", errors="replace") as f:  # read-only
                    text = f.read()
            except OSError as e:
                self.logger.warning(f"Skipping vault note {rel}: {e}")
                continue
            if rel in indexed:
                col.delete(where={"path": rel})
            title = os.path.splitext(os.path.basename(rel))[0]
            chunks = chunk_note(text)
            if chunks:
                col.add(
                    ids=[f"{rel}#{i}" for i in range(len(chunks))],
                    # The title goes into the embedded text so a note can be found by its name.
                    documents=[f"{title}\n{chunk}" for chunk in chunks],
                    metadatas=[{"path": rel, "title": title, "mtime_ns": mtime} for _ in chunks],
                )
            count += 1
        return count

    def start_indexing(self, refresh_seconds: float = REFRESH_SECONDS) -> None:
        """Updates the index on a background thread, so startup isn't blocked, then keeps it
        up to date every refresh_seconds until stop()."""

        def run() -> None:
            first = True
            while not self._stop.is_set():
                try:
                    count = self.build_index()
                    if first or count:
                        self.logger.info(
                            f"Knowledge vault index up to date ({count} notes re-indexed)."
                        )
                except Exception as e:
                    self.logger.error(f"Indexing the knowledge vault failed: {e}")
                if first:
                    self._first_pass_done.set()
                    first = False
                self._stop.wait(refresh_seconds)

        self._thread = threading.Thread(target=run, name="knowledge-vault-index", daemon=True)
        self._thread.start()

    def wait_for_index(self, timeout: float | None = None) -> None:
        """Blocks until the first indexing pass has finished (used by tests)."""
        if self._thread is not None:
            self._first_pass_done.wait(timeout)

    def stop(self) -> None:
        """Stops background indexing after the current note."""
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=10)

    def search(
        self,
        query: str,
        limit: int = MAX_SNIPPETS,
        min_similarity: float = MIN_SIMILARITY,
    ) -> list[VaultSnippet]:
        """The most relevant chunks, best first: at most `limit`, none below min_similarity."""
        if not query.strip():
            return []
        col = self.chroma_service.get_collection(COLLECTION_NAME)
        if col is None or col.count() == 0:
            return []
        results = col.query(
            query_texts=[query],
            n_results=limit,
            include=["documents", "metadatas", "distances"],
        )
        snippets: list[VaultSnippet] = []
        documents = (results.get("documents") or [[]])[0]
        metadatas = (results.get("metadatas") or [[]])[0]
        distances = (results.get("distances") or [[]])[0]
        for doc, meta, dist in zip(documents, metadatas, distances, strict=False):
            # Chroma's default space is squared L2; its default embeddings are unit length,
            # so cosine similarity = 1 - distance / 2.
            similarity = 1.0 - float(dist) / 2.0
            if similarity < min_similarity or not meta:
                continue
            title = str(meta.get("title", ""))
            text = doc.split("\n", 1)[1] if doc.startswith(f"{title}\n") else doc
            snippets.append(
                VaultSnippet(
                    path=str(meta.get("path", "")),
                    title=title,
                    text=text,
                    similarity=similarity,
                )
            )
        return snippets[:limit]
