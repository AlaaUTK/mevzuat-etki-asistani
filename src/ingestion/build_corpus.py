"""
İşlenmiş veri setini (data/processed) baştan üretir:

  1. data/raw/ altındaki PDF'leri ayrıştırır -> data/processed/<belge>.json
  2. Maddeler arası atıf grafını çıkarır      -> data/processed/citations_graph.json
  3. Madde embedding'lerini üretir            -> data/processed/embeddings.npy + embeddings_index.json

Kullanım:
    python -m src.ingestion.build_corpus             # embedding'ler artımlı (değişmeyen maddeler yeniden hesaplanmaz)
    python -m src.ingestion.build_corpus --force     # tüm embedding'leri sıfırdan üret
    python -m src.ingestion.build_corpus --no-embed  # yalnızca ayrıştırma + atıf grafı
"""

from __future__ import annotations

import sys
import time

from src.ingestion.citation_extractor import run_citation_extraction
from src.ingestion.document_parser import parse_all_documents
from src.ingestion.embedding_builder import build_embeddings


def main(argv: list[str]) -> None:
    t0 = time.time()
    docs = parse_all_documents()
    print(f"\n[1/3] {len(docs)} belge, {sum(len(d['maddeler']) for d in docs)} madde ayrıştırıldı.\n")
    run_citation_extraction()
    print("[2/3] Atıf grafı yazıldı.\n")
    if "--no-embed" in argv:
        print("[3/3] Embedding adımı atlandı (--no-embed).")
    else:
        build_embeddings(force="--force" in argv)
        print("[3/3] Embedding'ler yazıldı.")
    print(f"\nToplam süre: {time.time() - t0:.1f} sn")


if __name__ == "__main__":
    main(sys.argv[1:])
