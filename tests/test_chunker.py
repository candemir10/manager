"""Akıllı Markdown parçalayıcı (chunker) birim testleri."""

from __future__ import annotations

import re

from src.core.chunker import chunk_markdown


def test_large_markdown_table_is_never_split() -> None:
    """Hedef boyutu aşan büyük bir Markdown tablosu tek parçada ve bölünmeden kalmalıdır."""
    header = "| Değişken | Ortalama (M) | Standart Sapma (SD) | p değeri | Güven Aralığı (%95 CI) |"
    sep = "| --- | --- | --- | --- | --- |"
    rows = [
        f"| Psikolojik Dayanıklılık Ölçeği Madde {i:03d} | {3.12 + i * 0.01:.2f} | {0.84:.2f} | <.001 | [0.42, 0.78] |"
        for i in range(1, 65)
    ]
    big_table = "\n".join([header, sep, *rows])
    assert len(big_table) > 3500

    doc = (
        "<!-- SAYFA 1 -->\n\n"
        "# Giriş\n\n"
        + ("Bu bölüm araştırmanın kuramsal çerçevesini özetlemektedir. " * 25)
        + "\n\n<!-- SAYFA 2 -->\n\n"
        "## Bulgular ve İstatistiksel Tablo\n\n"
        + big_table
        + "\n\n<!-- SAYFA 3 -->\n\n"
        "## Tartışma\n\n"
        "Elde edilen bulgular literatürdeki çalışmalarla uyumludur."
    )

    chunks = chunk_markdown(doc, max_chars=3500)
    assert len(chunks) >= 3

    # Büyük tablo tam ve bölünmemiş olarak tek bir chunk içinde yer almalı
    matching_chunks = [c for c in chunks if big_table in c.text]
    assert len(matching_chunks) == 1

    # Hiçbir chunk'ta tablo satırı bölünmesi olmamalı
    table_row_prefix = "| Psikolojik Dayanıklılık Ölçeği Madde"
    chunks_with_rows = [c for c in chunks if table_row_prefix in c.text]
    assert len(chunks_with_rows) == 1


def test_page_markers_are_preserved_and_metadata_accurate() -> None:
    """Tüm <!-- SAYFA X --> etiketleri korunmalı ve parça sayfa aralıkları doğru izlenmelidir."""
    pages = []
    for p in range(1, 7):
        para = f"Sayfa {p} içeriği: " + ("Akademik psikoloji metni örneği. " * 35)
        pages.append(f"<!-- SAYFA {p} -->\n\n## Bölüm {p}\n\n{para}")
    doc = "\n\n".join(pages)

    chunks = chunk_markdown(doc, max_chars=1500)
    assert len(chunks) >= 3

    reconstructed = "\n\n".join(c.text for c in chunks)
    found_markers = re.findall(r"<!--\s*SAYFA\s+\d+\s*-->", reconstructed)
    assert found_markers == [f"<!-- SAYFA {p} -->" for p in range(1, 7)]

    for chunk in chunks:
        assert chunk.pages, f"Chunk {chunk.index} sayfa metadata'sı boş olmamalı"
        assert chunk.start_page == chunk.pages[0]
        assert chunk.end_page == chunk.pages[-1]
        assert chunk.start_page <= chunk.end_page


def test_oversized_paragraph_splits_without_data_loss() -> None:
    """Tablo olmayan aşırı uzun paragraflar veri kaybı olmadan bölünmelidir."""
    sentences = [f"Cümle numarası {i}, bilişsel psikoloji deneyini açıklamaktadır." for i in range(1, 80)]
    doc = "<!-- SAYFA 1 -->\n\n" + " ".join(sentences)

    chunks = chunk_markdown(doc, max_chars=800)
    assert len(chunks) >= 4
    assert "<!-- SAYFA 1 -->" in chunks[0].text

    joined = " ".join(c.text for c in chunks)
    for i in range(1, 80):
        assert f"Cümle numarası {i}," in joined
    for c in chunks:
        assert c.pages == (1,)
        assert c.start_page == 1
        assert c.end_page == 1


def test_empty_input_returns_empty_list() -> None:
    """Boş metin verildiğinde boş liste döndürmelidir."""
    assert chunk_markdown("") == []
    assert chunk_markdown("   \n\n  ") == []
