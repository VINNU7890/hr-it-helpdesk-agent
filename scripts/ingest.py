"""Standalone script to index HR/IT policy markdown files into ChromaDB."""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.rag import get_rag_store


def main() -> None:
    store = get_rag_store()
    summary = store.ingest_policies(reset=True)
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
