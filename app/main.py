"""FastAPI application serving the Acme Corp HR/IT Helpdesk Agent API & Web UI."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app.agent import AgentResponse, run_helpdesk_agent
from app.config import get_settings
from app.mcp_client import list_mcp_tools
from app.mcp_server import (
    db_backend_name,
    ensure_sqlite_initialized,
    query_all_tickets,
    query_employee_profile,
)
from app.rag import get_rag_store
from app.voice import handle_voice_audio, handle_voice_text

STATIC_DIR = Path(__file__).resolve().parent / "static"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    settings = get_settings()
    if not settings.is_postgres:
        ensure_sqlite_initialized(settings.database_url)
    # Warm up ChromaDB vector store on startup
    get_rag_store()
    yield


app = FastAPI(
    title="Acme Corp HR/IT Helpdesk Agent",
    description="LangGraph + ChromaDB RAG + MCP Postgres + Guardrails + Voice (STT/TTS)",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=2000)


class VoiceTextRequest(BaseModel):
    transcript: str = Field(..., min_length=1, max_length=2000)


@app.get("/", include_in_schema=False)
async def serve_ui():
    index_path = STATIC_DIR / "index.html"
    if not index_path.exists():
        raise HTTPException(status_code=404, detail="UI not found")
    return FileResponse(index_path)


@app.get("/api/health")
async def health() -> dict[str, Any]:
    settings = get_settings()
    store = get_rag_store()
    return {
        "status": "ok",
        "app": settings.app_name,
        "llm_provider": settings.llm_provider,
        "db_backend": db_backend_name(),
        "rag_chunks": store.collection.count(),
        "rag_collection": settings.rag_collection,
        "tts_voice": settings.tts_voice,
    }


@app.post("/api/chat", response_model=AgentResponse)
async def chat(req: ChatRequest) -> AgentResponse:
    return await run_helpdesk_agent(req.message, channel="text")


@app.post("/api/voice/ask-text")
async def voice_ask_text(req: VoiceTextRequest) -> dict[str, Any]:
    """Process a spoken transcript (from browser Web Speech STT) with full guardrails + server TTS."""
    return await handle_voice_text(req.transcript)


@app.post("/api/voice/ask")
async def voice_ask_audio(file: UploadFile = File(...)) -> dict[str, Any]:
    """Process an uploaded audio clip: Server STT -> Guardrails -> Agent -> Guardrails -> TTS MP3."""
    audio_bytes = await file.read()
    if not audio_bytes:
        raise HTTPException(status_code=400, detail="Empty audio file uploaded.")
    try:
        return await handle_voice_audio(
            audio_bytes,
            filename=file.filename or "audio.wav",
            mime_type=file.content_type or "audio/wav",
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/tickets")
async def list_tickets() -> dict[str, Any]:
    tickets = query_all_tickets(limit=50)
    return {"tickets": tickets, "count": len(tickets), "backend": db_backend_name()}


@app.get("/api/employees/{employee_id}")
async def get_employee(employee_id: str) -> dict[str, Any]:
    data = query_employee_profile(employee_id)
    if not data.get("found"):
        raise HTTPException(status_code=404, detail=data.get("error", "Not found"))
    return data


@app.get("/api/mcp/tools")
async def mcp_tools() -> dict[str, Any]:
    tools = await list_mcp_tools()
    return {"tools": tools, "count": len(tools), "transport": "stdio", "backend": db_backend_name()}


@app.post("/api/rag/reindex")
async def reindex_rag() -> dict[str, Any]:
    store = get_rag_store()
    return store.ingest_policies(reset=True)
