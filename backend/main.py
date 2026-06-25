"""
FastAPI surface for the BS Detector.

The endpoint is intentionally thin: load documents, run the pipeline, return the
typed report. All logic lives in the agents/orchestrator. The pipeline never
raises through to the client — agent failures are captured inside the report's
`agent_trace`/`errors` — so the only 500 path is a true infrastructure fault
(e.g. a missing API key), which we surface explicitly.
"""

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pathlib import Path

from llm import get_default_client
from agents.orchestrator import run_pipeline
from schema import VerificationReport

app = FastAPI(title="BS Detector", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5175"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

DOCUMENTS_DIR = Path(__file__).parent / "documents"


def load_documents() -> dict[str, str]:
    """Load all documents from the documents directory, keyed by file stem."""
    documents = {}
    for file_path in DOCUMENTS_DIR.glob("*.txt"):
        documents[file_path.stem] = file_path.read_text()
    return documents


@app.get("/health")
async def health():
    """Liveness probe; also reports how many case-file documents are loaded."""
    return {"status": "ok", "documents": len(load_documents())}


@app.post("/analyze", response_model=VerificationReport)
async def analyze() -> VerificationReport:
    """Run the multi-agent verification pipeline over the case file."""
    documents = load_documents()
    llm = get_default_client()
    return run_pipeline(llm, documents)
