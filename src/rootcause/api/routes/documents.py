"""Runbooks and postmortems, so the UI can open the documents an analysis used."""
from functools import lru_cache

from fastapi import APIRouter, Depends, HTTPException

from rootcause.api.schemas.incident import DocumentOut
from rootcause.core.security import require_api_key
from rootcause.rag.loader import Document, load_corpus

router = APIRouter(prefix="/documents", tags=["documents"])


@lru_cache(maxsize=1)
def _corpus() -> dict[str, Document]:
    return {d.doc_id: d for d in load_corpus()}


@router.get("/{doc_id}", response_model=DocumentOut, dependencies=[Depends(require_api_key)])
async def get_document(doc_id: str) -> DocumentOut:
    doc = _corpus().get(doc_id.upper())
    if doc is None:
        raise HTTPException(status_code=404, detail=f"Document {doc_id} not found")
    return DocumentOut(doc_id=doc.doc_id, title=doc.title, source=doc.source, content=doc.content, metadata=doc.metadata)
