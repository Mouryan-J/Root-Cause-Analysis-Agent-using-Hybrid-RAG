"""Sample incidents for trying the app (data/samples/incidents.json)."""
import json
from functools import lru_cache

from fastapi import APIRouter, Depends

from rootcause.api.schemas.incident import SampleIncident
from rootcause.core.security import require_api_key
from rootcause.rag.loader import DATA_DIR

router = APIRouter(prefix="/samples", tags=["samples"])

SAMPLES_PATH = DATA_DIR / "samples" / "incidents.json"


@lru_cache(maxsize=1)
def load_samples() -> list[SampleIncident]:
    if not SAMPLES_PATH.exists():
        return []
    return [SampleIncident(**s) for s in json.loads(SAMPLES_PATH.read_text(encoding="utf-8"))]


@router.get("/", response_model=list[SampleIncident], dependencies=[Depends(require_api_key)])
async def list_samples() -> list[SampleIncident]:
    return load_samples()
