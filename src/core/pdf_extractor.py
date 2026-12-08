"""PDF dosyalarından sayfa etiketli ve temiz akademik Markdown çıkarımı."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pymupdf4llm

PAGE_MARKER_TEMPLATE = "<!-- SAYFA {page_no} -->"

_PAGE_NUMBER_LINE_RE = re.compile(
    r"^\s*(?:\d{1,4}|-\s*\d{1,4}\s*-|(?:Page|Sayfa|p\.?)\s+\d{1,4}(?:\s*(?:of|/)\s*\d{1,4})?)\s*$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ExtractionResult:
    """PDF Markdown çıkarım sonucunu tutar."""

    markdown_text: str
    page_count: int
    intermediate_md_path: Path | None = None


def _normalize_header_footer_candidate(line: str) -> str:
    """Sayıları maskeleyerek tekrarlayan üst/alt bilgi satırlarını karşılaştırılabilir hale getirir."""
    cleaned = re.sub(r"\s+", " ", line.strip())
    return re.sub(r"\d+", "#", cleaned)


def _clean_page_edges(pages_text: list[str]) -> list[str]:
    """Sayfa başı/sonundaki izole sayfa numaralarını ve tekrarlayan running header/footer'ları temizler."""
    if not pages_text:
        return pages_text

    # İlk ve son anlamlı satırların frekansını analiz et (tekrarlayan running header/footer tespiti)
    top_candidates: list[str] = []
    bottom_candidates: list[str] = []

    split_pages: list[list[str]] = [text.splitlines() for text in pages_text]

    for lines in split_pages:
        non_empty = [ln for ln in lines if ln.strip()]
        if not non_empty:
            continue
        first_ln = non_empty[0]
        last_ln = non_empty[-1]
        if not first_ln.lstrip().startswith("|") and len(first_ln.strip()) <= 120:
            top_candidates.append(_normalize_header_footer_candidate(first_ln))
        if not last_ln.lstrip().startswith("|") and len(last_ln.strip()) <= 120:
            bottom_candidates.append(_normalize_header_footer_candidate(last_ln))

    min_repeat = max(3, int(len(pages_text) * 0.4)) if len(pages_text) >= 4 else 999
    repeated_tops = {k for k, v in Counter(top_candidates).items() if k and v >= min_repeat}
    repeated_bottoms = {k for k, v in Counter(bottom_candidates).items() if k and v >= min_repeat}

    cleaned_pages: list[str] = []
    for lines in split_pages:
        # Baştaki boş satırları atla
        start_idx = 0
        while start_idx < len(lines) and not lines[start_idx].strip():
            start_idx += 1

        # Sondaki boş satırları atla
        end_idx = len(lines) - 1
        while end_idx >= start_idx and not lines[end_idx].strip():
            end_idx -= 1

        if start_idx <= end_idx:
            first_ln = lines[start_idx]
            if not first_ln.lstrip().startswith("|") and (
                _PAGE_NUMBER_LINE_RE.match(first_ln)
                or _normalize_header_footer_candidate(first_ln) in repeated_tops
            ):
                start_idx += 1

        if start_idx <= end_idx:
            last_ln = lines[end_idx]
            if not last_ln.lstrip().startswith("|") and (
                _PAGE_NUMBER_LINE_RE.match(last_ln)
                or _normalize_header_footer_candidate(last_ln) in repeated_bottoms
            ):
                end_idx -= 1

        body = "\n".join(lines[start_idx : end_idx + 1]).strip()
        cleaned_pages.append(body)

    return cleaned_pages


def _extract_raw_page_chunks(pdf_path: Path) -> list[dict[str, Any]]:
    """pymupdf4llm.to_markdown çağrısını margins desteğiyle güvenli şekilde yürütür."""
    try:
        chunks = pymupdf4llm.to_markdown(
            str(pdf_path),
            page_chunks=True,
            margins=(0, 36, 0, 36),
        )
    except (TypeError, ValueError):
        # Kurulu pymupdf4llm sürümü margins parametresini desteklemiyorsa parametresiz devam et
        chunks = pymupdf4llm.to_markdown(str(pdf_path), page_chunks=True)

    if isinstance(chunks, str):
        return [{"text": chunks, "metadata": {"page": 1}}]
    return list(chunks)


def extract_pdf_to_markdown(
    pdf_path: str | Path,
    output_dir: str | Path | None = None,
    save_intermediate: bool = False,
) -> ExtractionResult:
    """Akademik PDF'i sayfa etiketli (`<!-- SAYFA N -->`) temiz Markdown metnine dönüştürür."""
    source_path = Path(pdf_path).expanduser().resolve()
    if not source_path.exists() or not source_path.is_file():
        raise FileNotFoundError(f"PDF dosyası bulunamadı: {source_path}")

    raw_chunks = _extract_raw_page_chunks(source_path)
    raw_texts = [str(chunk.get("text", "") or "") for chunk in raw_chunks]
    cleaned_texts = _clean_page_edges(raw_texts)

    labeled_pages: list[str] = []
    for idx, page_body in enumerate(cleaned_texts, start=1):
        marker = PAGE_MARKER_TEMPLATE.format(page_no=idx)
        if page_body:
            labeled_pages.append(f"{marker}\n\n{page_body}")
        else:
            labeled_pages.append(marker)

    combined_markdown = "\n\n".join(labeled_pages).strip() + "\n"

    intermediate_path: Path | None = None
    if save_intermediate and output_dir is not None:
        target_dir = Path(output_dir).expanduser().resolve()
        target_dir.mkdir(parents=True, exist_ok=True)
        intermediate_path = target_dir / f"{source_path.stem}_EN.md"
        intermediate_path.write_text(combined_markdown, encoding="utf-8")

    return ExtractionResult(
        markdown_text=combined_markdown,
        page_count=len(cleaned_texts),
        intermediate_md_path=intermediate_path,
    )
