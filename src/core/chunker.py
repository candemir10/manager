"""Başlık, sayfa etiketi ve Markdown tablo koruyucu akıllı metin parçalayıcı."""

from __future__ import annotations

import re
from dataclasses import dataclass

PAGE_MARKER_RE = re.compile(r"^\s*<!--\s*SAYFA\s+(\d+)\s*-->\s*$")
HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+\S")
SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")


@dataclass(frozen=True)
class Chunk:
    """Çeviri motoruna gönderilecek tek bir akıllı metin parçası."""

    index: int
    text: str
    pages: tuple[int, ...]
    start_page: int | None
    end_page: int | None


@dataclass(frozen=True)
class _Block:
    """Parçalama öncesi atomik Markdown yapı taşı."""

    kind: str  # "page_marker" | "heading" | "table" | "code" | "paragraph"
    text: str
    page: int | None


def _split_oversized_paragraph(text: str, max_chars: int) -> list[str]:
    """Tablo olmayan tek bir uzun paragrafı cümle veya satır sınırlarından böler."""
    if len(text) <= max_chars:
        return [text]

    lines = text.splitlines()
    pieces: list[str] = []
    current_lines: list[str] = []
    current_len = 0

    def _flush_lines() -> None:
        nonlocal current_len
        if current_lines:
            pieces.append("\n".join(current_lines))
            current_lines.clear()
            current_len = 0

    for line in lines:
        if len(line) <= max_chars:
            added = len(line) + (1 if current_lines else 0)
            if current_lines and current_len + added > max_chars:
                _flush_lines()
            current_lines.append(line)
            current_len += len(line) + (1 if len(current_lines) > 1 else 0)
            continue

        _flush_lines()
        sentences = SENTENCE_SPLIT_RE.split(line)
        sent_buf: list[str] = []
        sent_len = 0
        for sent in sentences:
            if len(sent) > max_chars:
                if sent_buf:
                    pieces.append(" ".join(sent_buf))
                    sent_buf.clear()
                    sent_len = 0
                # Son çare: boşluklardan böl
                words = sent.split(" ")
                w_buf: list[str] = []
                w_len = 0
                for word in words:
                    if w_buf and w_len + 1 + len(word) > max_chars:
                        pieces.append(" ".join(w_buf))
                        w_buf.clear()
                        w_len = 0
                    w_buf.append(word)
                    w_len += len(word) + (1 if len(w_buf) > 1 else 0)
                if w_buf:
                    pieces.append(" ".join(w_buf))
            else:
                added = len(sent) + (1 if sent_buf else 0)
                if sent_buf and sent_len + added > max_chars:
                    pieces.append(" ".join(sent_buf))
                    sent_buf.clear()
                    sent_len = 0
                sent_buf.append(sent)
                sent_len += len(sent) + (1 if len(sent_buf) > 1 else 0)
        if sent_buf:
            pieces.append(" ".join(sent_buf))

    _flush_lines()
    return pieces


def _parse_blocks(markdown_text: str, max_chars: int) -> list[_Block]:
    """Markdown metnini sayfa işaretleri, başlıklar, tablolar ve paragraflara ayırır."""
    lines = markdown_text.splitlines()
    blocks: list[_Block] = []
    current_page: int | None = None
    i = 0
    n = len(lines)

    while i < n:
        line = lines[i]

        if not line.strip():
            i += 1
            continue

        page_match = PAGE_MARKER_RE.match(line)
        if page_match:
            current_page = int(page_match.group(1))
            blocks.append(_Block(kind="page_marker", text=line.strip(), page=current_page))
            i += 1
            continue

        # Markdown tablo bloğu: '|' ile başlayan ardışık satırlar asla bölünmez
        if line.lstrip().startswith("|"):
            table_lines: list[str] = []
            while i < n and lines[i].lstrip().startswith("|"):
                table_lines.append(lines[i])
                i += 1
            blocks.append(_Block(kind="table", text="\n".join(table_lines), page=current_page))
            continue

        # Kod bloğu (``` ... ```)
        if line.lstrip().startswith("```"):
            code_lines: list[str] = [line]
            i += 1
            while i < n:
                code_lines.append(lines[i])
                if lines[i].lstrip().startswith("```"):
                    i += 1
                    break
                i += 1
            blocks.append(_Block(kind="code", text="\n".join(code_lines), page=current_page))
            continue

        # Markdown başlık satırı
        if HEADING_RE.match(line):
            blocks.append(_Block(kind="heading", text=line.rstrip(), page=current_page))
            i += 1
            continue

        # Paragraf / liste bloğu: boş satır, sayfa etiketi, başlık, tablo veya kod bloğuna kadar topla
        para_lines: list[str] = []
        while i < n:
            cur = lines[i]
            if (
                not cur.strip()
                or PAGE_MARKER_RE.match(cur)
                or cur.lstrip().startswith("|")
                or cur.lstrip().startswith("```")
                or HEADING_RE.match(cur)
            ):
                break
            para_lines.append(cur.rstrip())
            i += 1

        para_text = "\n".join(para_lines).strip()
        if para_text:
            for sub in _split_oversized_paragraph(para_text, max_chars):
                blocks.append(_Block(kind="paragraph", text=sub, page=current_page))

    return blocks


def chunk_markdown(markdown_text: str, max_chars: int = 3500) -> list[Chunk]:
    """Sayfa etiketlerini ve Markdown tablolarını bölmeden akıllı parçalara ayırır."""
    if not markdown_text or not markdown_text.strip():
        return []

    effective_max = max(500, int(max_chars))
    blocks = _parse_blocks(markdown_text, effective_max)
    if not blocks:
        return []

    chunks: list[Chunk] = []
    cur_blocks: list[_Block] = []
    cur_len = 0

    def _flush_chunk() -> None:
        nonlocal cur_len
        if not cur_blocks:
            return
        text = "\n\n".join(b.text for b in cur_blocks)
        seen_pages: list[int] = []
        for b in cur_blocks:
            if b.page is not None and b.page not in seen_pages:
                seen_pages.append(b.page)
        pages_tuple = tuple(seen_pages)
        chunks.append(
            Chunk(
                index=len(chunks),
                text=text,
                pages=pages_tuple,
                start_page=pages_tuple[0] if pages_tuple else None,
                end_page=pages_tuple[-1] if pages_tuple else None,
            )
        )
        cur_blocks.clear()
        cur_len = 0

    idx = 0
    total_blocks = len(blocks)
    while idx < total_blocks:
        block = blocks[idx]

        # Öncelik kuralı: sayfa etiketi veya başlığı yalnız bırakmamak için sonraki blokla birlikte değerlendir
        if block.kind in ("page_marker", "heading") and cur_blocks:
            lookahead_len = len(block.text)
            if idx + 1 < total_blocks:
                next_block = blocks[idx + 1]
                # Sonraki blok tablo ve tek başına çok büyükse bile sayfa etiketiyle kalabilsin diye yalnızca
                # normal bloklarda taşma kontrolü yap veya mevcut parça zaten büyükse önceden böl
                projected = cur_len + 2 + lookahead_len + 2 + len(next_block.text)
                if projected > effective_max:
                    _flush_chunk()

        sep_len = 2 if cur_blocks else 0
        if cur_blocks and (cur_len + sep_len + len(block.text) > effective_max):
            # Mevcut blok yalnızca page_marker/heading içeriyorsa ve ardından gelen blok tek başına max'ı aşıyorsa
            # (örneğin dev bir tablo), sayfa etiketini/başlığı tablodan koparma; birlikte tek chunk yap.
            only_markers_or_headings = all(b.kind in ("page_marker", "heading") for b in cur_blocks)
            if not (only_markers_or_headings and block.kind == "table"):
                _flush_chunk()
                sep_len = 0

        cur_blocks.append(block)
        cur_len += sep_len + len(block.text)

        # Tek başına hedef boyutu aşan tablo bloğu geldiyse kendi başına temiz bir parça olarak kapat
        if block.kind == "table" and len(block.text) >= effective_max:
            _flush_chunk()

        idx += 1

    _flush_chunk()
    return chunks
