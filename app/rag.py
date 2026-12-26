"""RAG pipeline backed by ChromaDB with section-level policy citations.

Uses cloud embeddings (Gemini or OpenAI) when configured with an API key and
`USE_CLOUD_EMBEDDINGS=true`. Otherwise uses a deterministic local 512-dim dense
embedding function so ChromaDB runs 100% offline with zero model downloads.
"""

from __future__ import annotations

import hashlib
import math
import re
from pathlib import Path
from typing import Any

import chromadb
from chromadb.api.types import Documents, EmbeddingFunction, Embeddings
from pydantic import BaseModel

from app.config import get_settings


STOPWORDS = {
    "a", "an", "the", "is", "are", "was", "were", "be", "been", "being",
    "to", "of", "in", "on", "at", "for", "with", "by", "from", "as",
    "and", "or", "but", "if", "then", "so", "do", "does", "did", "can",
    "could", "should", "would", "will", "what", "when", "where", "how",
    "who", "whom", "which", "this", "that", "these", "those", "it", "its",
    "i", "me", "my", "we", "our", "you", "your", "they", "their", "have",
    "has", "had", "about", "into", "up", "out", "any", "all", "get", "tell",
    "policy", "company", "acme", "corp", "employee", "employees",
}

# Lightweight domain synonym expansion improves recall in offline embeddings
SYNONYM_MAP: dict[str, list[str]] = {
    "pto": ["annual", "leave", "vacation", "paid", "time", "off"],
    "vacation": ["annual", "leave", "pto"],
    "sick": ["medical", "illness", "doctor", "leave"],
    "maternity": ["parental", "birthing", "leave"],
    "paternity": ["parental", "non-birthing", "leave"],
    "wfh": ["remote", "hybrid", "home", "office"],
    "laptop": ["hardware", "macbook", "thinkpad", "dell", "device"],
    "computer": ["laptop", "hardware", "refresh"],
    "2fa": ["mfa", "authentication", "yubikey", "okta"],
    "sso": ["okta", "login", "authentication", "reset"],
    "phish": ["phishing", "suspicious", "email"],
    "stolen": ["lost", "missing", "wipe", "security"],
    "resign": ["offboarding", "notice", "departure"],
    "quit": ["resign", "offboarding", "notice"],
    "training": ["learning", "course", "budget", "stipend"],
    "gym": ["wellness", "fitness", "reimbursement"],
    "expense": ["reimbursement", "receipt", "travel"],
    "hotel": ["lodging", "travel", "night"],
}


def _tokenize(text: str, expand_synonyms: bool = False) -> list[str]:
    words = re.findall(r"[a-z0-9&]+", text.lower())
    tokens: list[str] = []
    for w in words:
        if len(w) <= 1 or w in STOPWORDS:
            continue
        # Basic plural / suffix normalization
        stem = w
        if len(stem) > 4 and stem.endswith("ies"):
            stem = stem[:-3] + "y"
        elif len(stem) > 4 and stem.endswith("ing"):
            stem = stem[:-3]
        elif len(stem) > 4 and stem.endswith("es") and not stem.endswith("ses"):
            stem = stem[:-2]
        elif len(stem) > 3 and stem.endswith("s") and not stem.endswith("ss"):
            stem = stem[:-1]
        tokens.append(stem)
        if expand_synonyms:
            for syn in SYNONYM_MAP.get(w, []):
                tokens.append(syn)
            for syn in SYNONYM_MAP.get(stem, []):
                tokens.append(syn)
    return tokens


class LocalDenseEmbeddingFunction(EmbeddingFunction[Documents]):
    """Deterministic 512-dim L2-normalized dense embedding for offline ChromaDB."""

    def __init__(self, dim: int = 512) -> None:
        self.dim = dim

    @staticmethod
    def name() -> str:
        return "local_dense_hash_512"

    def get_config(self) -> dict[str, Any]:
        return {"dim": self.dim}

    @classmethod
    def build_from_config(cls, config: dict[str, Any]) -> "LocalDenseEmbeddingFunction":
        return cls(dim=int(config.get("dim", 512)))

    def _hash_feature(self, feature: str) -> tuple[int, float]:
        digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
        idx = int.from_bytes(digest[:4], "little") % self.dim
        sign = 1.0 if (digest[4] & 1) == 0 else -1.0
        return idx, sign

    def _embed_one(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        tokens = _tokenize(text, expand_synonyms=True)
        if not tokens:
            return vec

        # Unigrams (weighted strongly)
        for tok in tokens:
            idx, sign = self._hash_feature(f"u:{tok}")
            vec[idx] += sign * 2.0
            # Character 4-grams capture morphology/typos
            if len(tok) >= 4:
                for i in range(len(tok) - 3):
                    cidx, csign = self._hash_feature(f"c:{tok[i:i+4]}")
                    vec[cidx] += csign * 0.45

        # Bigrams capture multi-word policy concepts ("sick leave", "carry over", "refresh cycle")
        for i in range(len(tokens) - 1):
            idx, sign = self._hash_feature(f"b:{tokens[i]}_{tokens[i+1]}")
            vec[idx] += sign * 1.4

        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    def __call__(self, input: Documents) -> Embeddings:
        return [self._embed_one(doc) for doc in input]


class PolicyChunk(BaseModel):
    chunk_id: str
    doc_id: str
    doc_title: str
    section: str
    source_file: str
    category: str
    text: str
    score: float = 0.0


def parse_policy_markdown(path: Path) -> list[PolicyChunk]:
    """Split a policy markdown document into section-level chunks with metadata."""
    content = path.read_text(encoding="utf-8")
    title_match = re.search(r"^#\s+(.+)$", content, re.MULTILINE)
    doc_title = title_match.group(1).strip() if title_match else path.stem

    id_match = re.search(r"\*\*Document ID:\*\*\s*([A-Z0-9-]+)", content)
    doc_id = id_match.group(1).strip() if id_match else path.stem.upper()
    category = "HR" if doc_id.startswith("HR") else "IT"

    sections = re.split(r"(?=^##\s+)", content, flags=re.MULTILINE)
    chunks: list[PolicyChunk] = []
    idx = 0
    for sec in sections:
        sec = sec.strip()
        if not sec or not sec.startswith("## "):
            continue
        lines = sec.splitlines()
        heading = lines[0].lstrip("#").strip()
        body = "\n".join(lines[1:]).strip()
        if not body:
            continue
        idx += 1
        chunk_id = f"{doc_id}::sec-{idx}"
        chunks.append(
            PolicyChunk(
                chunk_id=chunk_id,
                doc_id=doc_id,
                doc_title=doc_title,
                section=heading,
                source_file=path.name,
                category=category,
                text=f"{doc_title} — {heading}\n{body}",
            )
        )
    return chunks


class PolicyRAGStore:
    """ChromaDB-backed policy retriever with hybrid cosine + keyword reranking."""

    def __init__(self) -> None:
        self.settings = get_settings()
        self.settings.chroma_dir.mkdir(parents=True, exist_ok=True)
        self.client = chromadb.PersistentClient(path=str(self.settings.chroma_dir))
        self.embedding_fn = self._build_embedding_fn()
        self.collection = self.client.get_or_create_collection(
            name=self.settings.rag_collection,
            embedding_function=self.embedding_fn,
            metadata={"hnsw:space": "cosine"},
        )
        if self.collection.count() == 0:
            self.ingest_policies()

    def _build_embedding_fn(self) -> EmbeddingFunction[Documents]:
        if self.settings.use_cloud_embeddings and self.settings.openai_api_key:
            from chromadb.utils.embedding_functions import OpenAIEmbeddingFunction

            return OpenAIEmbeddingFunction(
                api_key=self.settings.openai_api_key,
                model_name="text-embedding-3-small",
            )
        return LocalDenseEmbeddingFunction(dim=512)

    def ingest_policies(self, reset: bool = True) -> dict[str, Any]:
        """Load all markdown files from data/policies and index into ChromaDB."""
        if reset:
            try:
                self.client.delete_collection(self.settings.rag_collection)
            except Exception:
                pass
            self.collection = self.client.get_or_create_collection(
                name=self.settings.rag_collection,
                embedding_function=self.embedding_fn,
                metadata={"hnsw:space": "cosine"},
            )

        policy_files = sorted(self.settings.policies_dir.glob("*.md"))
        all_chunks: list[PolicyChunk] = []
        for path in policy_files:
            all_chunks.extend(parse_policy_markdown(path))

        if all_chunks:
            self.collection.upsert(
                ids=[c.chunk_id for c in all_chunks],
                documents=[c.text for c in all_chunks],
                metadatas=[
                    {
                        "doc_id": c.doc_id,
                        "doc_title": c.doc_title,
                        "section": c.section,
                        "source_file": c.source_file,
                        "category": c.category,
                    }
                    for c in all_chunks
                ],
            )
        return {
            "files_indexed": len(policy_files),
            "chunks_indexed": len(all_chunks),
            "collection": self.settings.rag_collection,
            "persist_dir": str(self.settings.chroma_dir),
        }

    def search(self, query: str, top_k: int | None = None, min_score: float | None = None) -> list[PolicyChunk]:
        """Retrieve policy chunks with hybrid cosine similarity + lexical overlap score."""
        k = top_k or self.settings.rag_top_k
        threshold = self.settings.rag_min_score if min_score is None else min_score

        count = self.collection.count()
        if count == 0:
            return []

        n_results = min(max(k * 2, 8), count)
        results = self.collection.query(
            query_texts=[query],
            n_results=n_results,
            include=["documents", "metadatas", "distances"],
        )

        ids = results.get("ids", [[]])[0]
        docs = results.get("documents", [[]])[0]
        metas = results.get("metadatas", [[]])[0]
        dists = results.get("distances", [[]])[0]

        q_tokens = set(_tokenize(query, expand_synonyms=True))
        raw_q_tokens = set(_tokenize(query, expand_synonyms=False))

        candidates: list[PolicyChunk] = []
        for chunk_id, text, meta, dist in zip(ids, docs, metas, dists):
            cosine_sim = max(0.0, min(1.0, 1.0 - float(dist)))
            doc_tokens = set(_tokenize(text, expand_synonyms=True))
            heading_tokens = set(_tokenize(meta.get("section", ""), expand_synonyms=True))

            overlap_expanded = len(q_tokens & doc_tokens) / max(len(q_tokens), 1)
            overlap_exact = len(raw_q_tokens & doc_tokens) / max(len(raw_q_tokens), 1)
            heading_boost = 0.26 * (len(raw_q_tokens & heading_tokens) / max(len(raw_q_tokens), 1))

            hybrid_score = round(
                min(1.0, 0.42 * cosine_sim + 0.34 * overlap_exact + 0.14 * overlap_expanded + heading_boost),
                3,
            )

            candidates.append(
                PolicyChunk(
                    chunk_id=chunk_id,
                    doc_id=str(meta.get("doc_id", "")),
                    doc_title=str(meta.get("doc_title", "")),
                    section=str(meta.get("section", "")),
                    source_file=str(meta.get("source_file", "")),
                    category=str(meta.get("category", "HR")),
                    text=text,
                    score=hybrid_score,
                )
            )

        candidates.sort(key=lambda c: c.score, reverse=True)
        filtered = [c for c in candidates if c.score >= threshold]
        if len(filtered) <= 1 or not raw_q_tokens:
            return filtered[:k]

        # Greedy query-token coverage reranking (MMR-style):
        # ensures multi-part questions ("password requirements AND stolen laptop")
        # select complementary sections covering uncovered query terms.
        # Note: compute coverage using section heading + body (excluding doc title
        # so a title like "Passwords" doesn't mask an uncovered Password section).
        def _section_tokens(chunk: PolicyChunk) -> set[str]:
            parts = chunk.text.split(" — ", 1)
            body_part = parts[1] if len(parts) > 1 else chunk.text
            return set(_tokenize(body_part, expand_synonyms=False))

        selected: list[PolicyChunk] = [filtered[0]]
        covered = _section_tokens(filtered[0]) & raw_q_tokens
        remaining = filtered[1:]
        while remaining and len(selected) < k:
            uncovered = raw_q_tokens - covered
            if not uncovered:
                selected.extend(remaining[: k - len(selected)])
                break
            def _mmr_score(idx: int) -> float:
                toks = _section_tokens(remaining[idx])
                new_cov = len(uncovered & toks) / max(len(uncovered), 1)
                redundancy = len((covered & raw_q_tokens) & toks) / max(len(covered & raw_q_tokens), 1)
                return remaining[idx].score + 0.45 * new_cov - 0.20 * redundancy

            best_idx = max(range(len(remaining)), key=_mmr_score)
            chosen = remaining.pop(best_idx)
            selected.append(chosen)
            covered |= _section_tokens(chosen) & raw_q_tokens
        return selected


_store_singleton: PolicyRAGStore | None = None


def get_rag_store() -> PolicyRAGStore:
    global _store_singleton
    if _store_singleton is None:
        _store_singleton = PolicyRAGStore()
    return _store_singleton
