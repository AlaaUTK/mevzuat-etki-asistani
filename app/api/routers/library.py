"""Ortak mevzuat külliyatı uç noktaları (tüm kullanıcılar için salt okunur)."""
from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException

from app.api.deps import (
    current_user,
    registry,
)

router = APIRouter()


# ----------------------------------------------------------------------
# Külliyat (tüm kullanıcılar için ortak, salt okunur)
# ----------------------------------------------------------------------
@router.get("/api/corpus")
def get_corpus(_: Dict[str, Any] = Depends(current_user)) -> Dict[str, Any]:
    info = registry.corpus_info()
    info["full_graph_data"] = registry.full_graph_data
    return info


@router.get("/api/library/document")
def get_library_document(mevzuat_id: str, _: Dict[str, Any] = Depends(current_user)) -> Dict[str, Any]:
    doc = registry.doc_loader.get_full_document(mevzuat_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Mevzuat belgesi bulunamadı.")
    return doc
