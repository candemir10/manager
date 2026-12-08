"""Çeviri kalitesi iyileştirmeleri (ön temizleme, sıcaklık, bağlam, ön-tarama ve üslup) testleri."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from src.core.chunker import Chunk
from src.core.pdf_extractor import clean_extracted_markdown
from src.core.translator import (
    _extract_last_sentences,
    build_system_instruction,
    extract_first_pages_text,
    translate_chunks,
)


def test_clean_extracted_markdown_preserves_structure_and_joins_broken_lines() -> None:
    """Tablo, başlık, HTML yorumu ve \\n\\n korunurken tireli ve kırık satırlar birleşmelidir."""
    raw = (
        "<!-- SAYFA 1 -->\n\n"
        "# Introduction\n\n"
        "Cognitive disso-\n"
        "nance theory explains how psycho-\n"
        "logical tension motivates\n"
        "attitude change in\n"
        "experimental settings.\n\n"
        "## Method\n\n"
        "- First bullet item wraps\n"
        "across two lines.\n"
        "- Second bullet item stays separate.\n\n"
        "| Variable | Mean | SD |\n"
        "| --- | --- | --- |\n"
        "| Self-Efficacy | 4.12 | 0.65 |\n"
        "| Resilience | 3.88 | 0.72 |\n\n"
        "```python\n"
        "x = 1\n"
        "y = 2\n"
        "```"
    )

    cleaned = clean_extracted_markdown(raw)

    assert "<!-- SAYFA 1 -->\n\n# Introduction\n\n" in cleaned
    assert (
        "Cognitive dissonance theory explains how psychological tension motivates "
        "attitude change in experimental settings."
    ) in cleaned
    assert "- First bullet item wraps across two lines.\n- Second bullet item stays separate." in cleaned
    assert (
        "| Variable | Mean | SD |\n"
        "| --- | --- | --- |\n"
        "| Self-Efficacy | 4.12 | 0.65 |\n"
        "| Resilience | 3.88 | 0.72 |"
    ) in cleaned
    assert "```python\nx = 1\ny = 2\n```" in cleaned


def test_system_instruction_contains_passive_voice_and_references_rules() -> None:
    """Sistem talimatı doğal Türkçe edilgen üslup ve References/Bibliography koruma kuralını içermelidir."""
    instruction = build_system_instruction(
        preserve_english_terms=True,
        custom_glossary="affect -> duygulanım",
        extracted_terms=["self-efficacy -> öz-yeterlik", "resilience -> psikolojik dayanıklılık"],
    )
    assert "edilgen üslup" in instruction
    assert "References" in instruction and "Bibliography" in instruction
    assert "HİÇ ÇEVİRMEDEN" in instruction
    assert "self-efficacy -> öz-yeterlik" in instruction
    assert "affect -> duygulanım" in instruction


def test_extract_last_sentences_returns_last_two_sentences() -> None:
    """Son 2 cümle sayfa etiketleri ayıklanarak doğru çıkarılmalıdır."""
    text = (
        "<!-- SAYFA 2 -->\n\n"
        "First sentence explains the sample (N = 120). "
        "Second sentence reports M = 3.45 and p < .05. "
        "Third sentence concludes the paragraph cleanly."
    )
    tail = _extract_last_sentences(text, count=2)
    assert "First sentence" not in tail
    assert "Second sentence reports M = 3.45 and p < .05." in tail
    assert "Third sentence concludes the paragraph cleanly." in tail


def test_translate_chunks_prescan_context_and_temperature(tmp_path: Path) -> None:
    """Ön-tarama (15 terim), temperature=0.15 ve önceki parçanın 2 cümlelik EN+TR bağlamı doğrulanır."""
    chunks = [
        Chunk(
            index=0,
            text=(
                "<!-- SAYFA 1 -->\n\n"
                "# Abstract\n\n"
                "First page intro sentence one. Self-efficacy predicted academic resilience. "
                "Cognitive flexibility mediated this association."
            ),
            pages=(1,),
            start_page=1,
            end_page=1,
        ),
        Chunk(
            index=1,
            text="<!-- SAYFA 2 -->\n\n## Method\n\nParticipants completed two standardized scales.",
            pages=(2,),
            start_page=2,
            end_page=2,
        ),
        Chunk(
            index=2,
            text="<!-- SAYFA 3 -->\n\n## References\n\nBandura, A. (1997). Self-efficacy. Freeman.",
            pages=(3,),
            start_page=3,
            end_page=3,
        ),
    ]

    assert "<!-- SAYFA 3 -->" not in extract_first_pages_text(chunks, max_pages=2)

    recorded_calls: list[dict] = []

    class _FakeModels:
        def generate_content(self, *, model: str, contents: str, config: object):  # noqa: ANN202
            recorded_calls.append({"model": model, "contents": contents, "config": config})
            if len(recorded_calls) == 1:
                # Ön-tarama yanıtı: 15 terim
                terms = "\n".join(
                    f"{i}. term_{i} -> terim_{i}" for i in range(1, 16)
                )
                return SimpleNamespace(text=terms)
            if len(recorded_calls) == 2:
                return SimpleNamespace(
                    text=(
                        "<!-- SAYFA 1 -->\n\n# Özet\n\n"
                        "İlk sayfa giriş cümlesi bir. Öz-yeterlik akademik dayanıklılığı yordamıştır. "
                        "Bilişsel esneklik bu ilişkiye aracılık etmiştir."
                    )
                )
            if len(recorded_calls) == 3:
                return SimpleNamespace(
                    text="<!-- SAYFA 2 -->\n\n## Yöntem\n\nKatılımcılar iki standart ölçeği tamamlamıştır."
                )
            return SimpleNamespace(
                text="<!-- SAYFA 3 -->\n\n## References\n\nBandura, A. (1997). Self-efficacy. Freeman."
            )

    class _FakeClient:
        def __init__(self, api_key: str) -> None:
            self.api_key = api_key
            self.models = _FakeModels()

    with patch("src.core.translator.genai.Client", _FakeClient):
        res = translate_chunks(
            chunks=chunks,
            api_key="test-key",
            model="gemini-3.5-flash-lite",
            output_dir=tmp_path,
            pdf_stem="sample",
            delay_seconds=0,
        )

    assert len(recorded_calls) == 4  # 1 ön-tarama + 3 parça
    assert len(res.extracted_terms) == 15

    # Tüm çağrılarda temperature=0.15 olmalı
    for call in recorded_calls:
        assert call["config"].temperature == 0.15

    # Parça çevirilerinin system_instruction'ı 15 terimi içermeli
    for call in recorded_calls[1:]:
        sys_inst = call["config"].system_instruction
        assert "term_1 -> terim_1" in sys_inst
        assert "term_15 -> terim_15" in sys_inst

    # Parça 2 çağrısı, Parça 1'in son 2 EN ve son 2 TR cümlesini bağlam olarak almalı
    chunk2_prompt = recorded_calls[2]["contents"]
    assert "[SALT OKUNUR BAĞLAM REFERANSI" in chunk2_prompt
    assert "Self-efficacy predicted academic resilience." in chunk2_prompt
    assert "Cognitive flexibility mediated this association." in chunk2_prompt
    assert "Öz-yeterlik akademik dayanıklılığı yordamıştır." in chunk2_prompt
    assert "Bilişsel esneklik bu ilişkiye aracılık etmiştir." in chunk2_prompt

    # Tamamlanınca checkpoint temizlenmiş olmalı
    assert not (tmp_path / ".sample_checkpoint.json").exists()
