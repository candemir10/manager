"""Bilingual (iki dilli) PDF çıktısı ve PPTX şablon (sablon_pptx) desteği birim testleri."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image
from pptx import Presentation
from pptx.util import Inches

from src.config import AppConfig, load_config, save_config
from src.core.chunker import Chunk
from src.core.pdf_exporter import build_bilingual_html, export_translation
from src.core.translator import build_bilingual_markdown, translate_chunks
from src.mcp_server.server import pptx_olustur


def test_bilingual_markdown_and_html_pairing() -> None:
    """Bilingual modda her paragrafın üstünde küçük gri İngilizce, altında Türkçe çeviri yer almalıdır."""
    en_chunk = (
        "<!-- SAYFA 1 -->\n\n"
        "# Introduction\n\n"
        "Self-efficacy shapes academic persistence."
    )
    tr_chunk = (
        "<!-- SAYFA 1 -->\n\n"
        "# Giriş\n\n"
        "Öz-yeterlik akademik azmi şekillendirmektedir."
    )

    bilingual_md = build_bilingual_markdown([(en_chunk, tr_chunk)])
    assert "<!-- BILINGUAL_PAIR_START -->" in bilingual_md
    assert "Self-efficacy shapes academic persistence." in bilingual_md
    assert "Öz-yeterlik akademik azmi şekillendirmektedir." in bilingual_md

    html_out = build_bilingual_html(bilingual_md, title="Test Bilingual")
    assert "color: #64748b;" in html_out
    assert "font-size: 8.5pt;" in html_out
    assert '<div class="bilingual-en">' in html_out
    assert '<div class="bilingual-tr">' in html_out

    # İngilizce orijinal, Türkçe çeviriden önce gelmeli
    en_pos = html_out.index("Self-efficacy shapes academic persistence.")
    tr_pos = html_out.index("Öz-yeterlik akademik azmi şekillendirmektedir.")
    assert en_pos < tr_pos


def test_translate_chunks_bilingual_and_config_roundtrip(tmp_path: Path) -> None:
    """translate_chunks(bilingual=True) hem TR hem Bilingual Markdown üretmeli; AppConfig bilingual_mode saklamalıdır."""
    cfg_path = tmp_path / "config.json"
    save_config(AppConfig(api_key="k", bilingual_mode=True), config_path=cfg_path)
    loaded = load_config(config_path=cfg_path)
    assert loaded.bilingual_mode is True

    chunks = [
        Chunk(
            index=0,
            text="<!-- SAYFA 1 -->\n\nResilience predicts psychological well-being.",
            pages=(1,),
            start_page=1,
            end_page=1,
        )
    ]

    calls = 0

    class _FakeModels:
        def generate_content(self, *, model: str, contents: str, config: object):  # noqa: ANN202
            nonlocal calls
            calls += 1
            if calls == 1:
                return SimpleNamespace(text="1. resilience -> psikolojik dayanıklılık")
            return SimpleNamespace(
                text="<!-- SAYFA 1 -->\n\nPsikolojik dayanıklılık psikolojik iyi oluşu yordamaktadır."
            )

    class _FakeClient:
        def __init__(self, api_key: str) -> None:
            self.models = _FakeModels()

    with patch("src.core.translator.genai.Client", _FakeClient):
        res = translate_chunks(
            chunks=chunks,
            api_key="test-key",
            model="gemini-3.5-flash-lite",
            output_dir=tmp_path,
            pdf_stem="makale",
            delay_seconds=0,
            bilingual=True,
        )

    assert res.bilingual_markdown
    assert "Resilience predicts psychological well-being." in res.bilingual_markdown
    assert "Psikolojik dayanıklılık psikolojik iyi oluşu yordamaktadır." in res.bilingual_markdown

    # export_translation mock PDF renderer ile _BILINGUAL.pdf yolunu üretmeli
    def _fake_render(browser_path: Path | None, html_path: Path, pdf_path: Path) -> None:
        pdf_path.write_bytes(b"%PDF-1.4\n%fake\n")

    with (
        patch("src.core.pdf_exporter._find_headless_browser", return_value=Path("/usr/bin/chrome")),
        patch("src.core.pdf_exporter._render_pdf_with_browser", side_effect=_fake_render),
    ):
        exp = export_translation(
            translated_markdown=res.translated_markdown,
            output_dir=tmp_path,
            base_name="makale",
            bilingual_markdown=res.bilingual_markdown,
        )

    assert exp.md_path == (tmp_path / "makale_TR.md").resolve()
    assert exp.pdf_path == (tmp_path / "makale_TR.pdf").resolve()
    assert exp.bilingual_pdf_path == (tmp_path / "makale_BILINGUAL.pdf").resolve()
    assert exp.bilingual_pdf_path.exists()


def test_pptx_olustur_with_template(tmp_path: Path) -> None:
    """sablon_pptx verildiğinde şablon slayt düzenleri üzerinden sunum üretilmelidir."""
    template_path = tmp_path / "kurumsal_sablon.pptx"
    tpl = Presentation()
    tpl.slide_width = Inches(13.333)
    tpl.slide_height = Inches(7.5)
    dummy_slide = tpl.slides.add_slide(tpl.slide_layouts[0])
    dummy_slide.shapes.title.text = "Silinecek Şablon Örnek Slaytı"
    tpl.save(str(template_path))

    img_path = tmp_path / "tablo.png"
    Image.new("RGB", (400, 200), color=(220, 230, 240)).save(img_path)

    out_pptx = tmp_path / "sunum_sablonlu.pptx"
    result_path = pptx_olustur(
        cikti_yolu=str(out_pptx),
        sunum_basligi="Akademik Sunum",
        alt_baslik="Şablon Testi",
        slaytlar=[
            {
                "baslik": "Bulgular",
                "maddeler": [f"Bulgu maddesi {i}" for i in range(1, 8)],  # taşma: 5 + 2 slayt
                "gorsel_yolu": str(img_path),
                "notlar": "Şablon notu",
            }
        ],
        kaynakcalar=[f"Yazar {i} (2025). Çalışma {i}." for i in range(1, 8)],  # 7 kaynak -> 2 slayt
        kaynakca_formati="APA 7",
        sablon_pptx=str(template_path),
    )

    prs = Presentation(result_path)
    # 1 kapak + 2 içerik + 2 kaynakça = 5 slayt (dummy şablon slaytı temizlenmiş olmalı)
    assert len(prs.slides) == 5
    assert prs.slides[0].shapes.title.text == "Akademik Sunum"
    assert prs.slides[1].shapes.title.text == "Bulgular"
    assert prs.slides[2].shapes.title.text == "Bulgular (devam)"
    assert "Kaynakça (APA 7 - 1/2)" in prs.slides[3].shapes.title.text
    assert "Kaynakça (APA 7 - 2/2)" in prs.slides[4].shapes.title.text


def test_pptx_olustur_invalid_template_returns_error(tmp_path: Path) -> None:
    """Olmayan bir sablon_pptx yolu verildiğinde açıklayıcı hata döndürmelidir."""
    err = pptx_olustur(
        cikti_yolu=str(tmp_path / "out.pptx"),
        sunum_basligi="Başlık",
        alt_baslik="Alt",
        slaytlar=[],
        kaynakcalar=[],
        sablon_pptx=str(tmp_path / "yok.pptx"),
    )
    assert err.startswith("Hata:")
