"""Voice pipeline (STT + TTS) enforcing the exact same LangGraph guardrails.

- Speech-to-Text (STT):
  1. Gemini audio transcription when `GEMINI_API_KEY` is configured.
  2. SpeechRecognition (Google Web Speech) fallback for WAV/AIFF/FLAC audio uploads.
  3. Browser Web Speech API transcript handoff via `/api/voice/ask-text`.
- Text-to-Speech (TTS):
  - Microsoft Edge Neural TTS (`edge-tts`) generating natural MP3 audio on the server.
  - Strips markdown formatting before speaking so responses sound natural.
- Guardrail parity:
  - Every voice query flows through `run_helpdesk_agent(transcript, channel="voice")`,
    so prompt injection blocking, PII redaction, and off-topic refusal are 100% identical.
"""

from __future__ import annotations

import base64
import io
import os
import re
import tempfile
from typing import Any

from app.agent import AgentResponse, run_helpdesk_agent
from app.config import get_settings


def strip_markdown_for_speech(text: str) -> str:
    """Clean markdown symbols and technical tags so TTS sounds natural."""
    cleaned = re.sub(r"\[([A-Z]{2}-POL-\d+)\s*§\s*([^\]]+)\]", r"according to policy \1, \2", text)
    cleaned = re.sub(r"`([^`]+)`", r"\1", cleaned)
    cleaned = re.sub(r"\*\*([^*]+)\*\*", r"\1", cleaned)
    cleaned = re.sub(r"\*([^*]+)\*", r"\1", cleaned)
    cleaned = re.sub(r"_([^_]+)_", r"\1", cleaned)
    cleaned = re.sub(r"^\s*[-•*]\s+", "", cleaned, flags=re.MULTILINE)
    cleaned = re.sub(r"\|", " ", cleaned)
    cleaned = re.sub(r"#{1,6}\s+", "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


async def transcribe_audio_bytes(audio_bytes: bytes, filename: str = "audio.wav", mime_type: str = "audio/wav") -> str:
    """Transcribe uploaded audio bytes to text."""
    settings = get_settings()

    if settings.gemini_api_key:
        try:
            from google import genai
            from google.genai import types

            client = genai.Client(api_key=settings.gemini_api_key)
            response = client.models.generate_content(
                model=settings.gemini_model,
                contents=[
                    types.Part.from_bytes(data=audio_bytes, mime_type=mime_type),
                    "Transcribe this speech accurately. Return only the spoken transcript text.",
                ],
            )
            transcript = (response.text or "").strip()
            if transcript:
                return transcript
        except Exception:
            pass

    # Fallback: SpeechRecognition on WAV/FLAC/AIFF
    try:
        import speech_recognition as sr

        recognizer = sr.Recognizer()
        with sr.AudioFile(io.BytesIO(audio_bytes)) as source:
            audio_data = recognizer.record(source)
        return recognizer.recognize_google(audio_data).strip()
    except Exception as exc:
        raise ValueError(
            "Could not transcribe uploaded audio server-side. "
            "Upload a clean PCM WAV file, configure GEMINI_API_KEY, or use the live browser microphone button."
        ) from exc


async def synthesize_speech_audio(text: str) -> tuple[bytes | None, str | None, str]:
    """Convert text to audio: tries Edge Neural TTS (MP3), then offline pyttsx3 (WAV)."""
    settings = get_settings()
    if not settings.enable_server_tts:
        return None, None, "browser-speech-synthesis"
    spoken = strip_markdown_for_speech(text)
    if not spoken:
        return None, None, "browser-speech-synthesis"

    # 1. Try Microsoft Edge Neural TTS (MP3)
    try:
        import edge_tts

        communicate = edge_tts.Communicate(text=spoken, voice=settings.tts_voice)
        audio_chunks: list[bytes] = []
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                audio_chunks.append(chunk["data"])
        if audio_chunks:
            return b"".join(audio_chunks), "audio/mpeg", "edge-tts"
    except Exception:
        pass

    # 2. Offline fallback via pyttsx3 (Windows SAPI / Linux eSpeak -> WAV bytes)
    tmp_path: str | None = None
    try:
        import pyttsx3

        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
            tmp_path = tmp.name
        engine = pyttsx3.init()
        engine.setProperty("rate", 175)
        engine.save_to_file(spoken, tmp_path)
        engine.runAndWait()
        engine.stop()
        with open(tmp_path, "rb") as fh:
            wav_bytes = fh.read()
        if wav_bytes:
            return wav_bytes, "audio/wav", "pyttsx3-offline"
    except Exception:
        pass
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass

    return None, None, "browser-speech-synthesis"


async def handle_voice_text(transcript: str) -> dict[str, Any]:
    """Run identical guardrails + LangGraph agent on a voice transcript and return spoken audio."""
    agent_resp: AgentResponse = await run_helpdesk_agent(transcript, channel="voice")
    spoken_text = strip_markdown_for_speech(agent_resp.answer)
    audio_bytes, audio_mime, tts_engine = await synthesize_speech_audio(spoken_text)
    return {
        "transcript": transcript,
        "spoken_text": spoken_text,
        "audio_base64": base64.b64encode(audio_bytes).decode("ascii") if audio_bytes else None,
        "audio_mime": audio_mime,
        "tts_engine": tts_engine,
        "agent": agent_resp.model_dump(),
    }


async def handle_voice_audio(audio_bytes: bytes, filename: str = "audio.wav", mime_type: str = "audio/wav") -> dict[str, Any]:
    """End-to-end server STT -> Guardrails -> LangGraph Agent -> Guardrails -> TTS MP3."""
    transcript = await transcribe_audio_bytes(audio_bytes, filename=filename, mime_type=mime_type)
    result = await handle_voice_text(transcript)
    result["stt_engine"] = "gemini" if get_settings().gemini_api_key else "speech_recognition"
    return result
