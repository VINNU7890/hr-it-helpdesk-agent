"""Centralized configuration for the HR/IT Helpdesk Agent."""

from __future__ import annotations

import os
from pathlib import Path
from functools import lru_cache
from dotenv import load_dotenv
from pydantic import BaseModel

ROOT_DIR = Path(__file__).resolve().parent.parent
load_dotenv(ROOT_DIR / ".env")


class Settings(BaseModel):
    app_name: str = "Acme HR/IT Helpdesk Agent"
    root_dir: Path = ROOT_DIR
    policies_dir: Path = ROOT_DIR / "data" / "policies"
    chroma_dir: Path = Path(os.getenv("CHROMA_PERSIST_DIR", str(ROOT_DIR / "data" / "chroma_db")))
    init_sql_path: Path = ROOT_DIR / "db" / "init.sql"

    # Database: use postgresql://... in Docker Compose; defaults to local SQLite mirror
    database_url: str = os.getenv(
        "DATABASE_URL",
        f"sqlite:///{(ROOT_DIR / 'data' / 'helpdesk.db').as_posix()}",
    )

    # Optional LLM provider credentials
    gemini_api_key: str = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or ""
    gemini_model: str = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
    openai_api_key: str = os.getenv("OPENAI_API_KEY", "")
    openai_model: str = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
    use_cloud_embeddings: bool = os.getenv("USE_CLOUD_EMBEDDINGS", "false").lower() == "true"

    # Voice settings
    tts_voice: str = os.getenv("TTS_VOICE", "en-US-AriaNeural")
    enable_server_tts: bool = os.getenv("ENABLE_SERVER_TTS", "true").lower() == "true"

    # RAG settings
    rag_collection: str = os.getenv("RAG_COLLECTION", "hr_it_policies")
    rag_top_k: int = int(os.getenv("RAG_TOP_K", "4"))
    rag_min_score: float = float(os.getenv("RAG_MIN_SCORE", "0.24"))

    @property
    def is_postgres(self) -> bool:
        return self.database_url.startswith(("postgres://", "postgresql://"))

    @property
    def llm_provider(self) -> str:
        if self.gemini_api_key:
            return "gemini"
        if self.openai_api_key:
            return "openai"
        return "deterministic"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
