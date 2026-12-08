"""Akademik makale okuma, tablo kırpma, künye çıkarma ve PPTX üretimi için yerel FastMCP (stdio) sunucusu."""

from __future__ import annotations

import math
import re
import sys
from pathlib import Path
from typing import Any

import pymupdf
from mcp.server.fastmcp import FastMCP
from PIL import Image
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.text import PP_ALIGN
from pptx.util import Inches, Pt

# Doğrudan script olarak çalıştırılırsa proje kökünü sys.path'e ekle
if __package__ in (None, ""):
    _project_root = Path(__file__).resolve().parent.parent.parent
    if str(_project_root) not in sys.path:
        sys.path.insert(0, str(_project_root))

mcp = FastMCP("academic-pdf-mcp")

_PAGE_TAG_RE = re.compile(r"<!--\s*SAYFA\s+(\d+)\s*-->")
_REFERENCE_HEADING_RE = re.compile(
    r"(?:^|\n)\s{0,3}(?:#{1,6}\s*)?(?:\*{1,2})?\s*(?:References|Bibliography|Kaynakça)\s*(?:\*{1,2})?\s*(?:$|\n)",
    re.IGNORECASE,
)

MAX_BULLETS_PER_SLIDE = 5
MAX_CHARS_PER_SLIDE = 600
MAX_REFS_PER_SLIDE = 6


def _parse_pages_from_markdown(md_path: Path) -> tuple[dict[int, str], list[int]]:
    """Sayfa etiketli Markdown dosyasını `{sayfa_no: icerik}` sözlüğüne ayrıştırır."""
    content = md_path.read_text(encoding="utf-8")
    matches = list(_PAGE_TAG_RE.finditer(content))
    if not matches:
        return {}, []

    pages: dict[int, str] = {}
    order: list[int] = []
    for idx, match in enumerate(matches):
        page_no = int(match.group(1))
        start = match.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(content)
        page_text = content[start:end].strip()
        pages[page_no] = page_text
        order.append(page_no)
    return pages, order


@mcp.tool()
def sayfa_oku(md_yolu: str, sayfalar: list[int]) -> str:
    """Sayfa etiketli (.md) dosyadan yalnızca belirtilen sayfa numaralarının içeriğini döndürür."""
    md_path = Path(md_yolu).expanduser()
    if not md_path.exists() or not md_path.is_file():
        return f"Hata: Belirtilen Markdown dosyası bulunamadı: {md_path}"

    if not sayfalar:
        return "Uyarı: Okunacak sayfa listesi boş gönderildi."

    try:
        pages, available_order = _parse_pages_from_markdown(md_path)
    except OSError as exc:
        return f"Hata: Markdown dosyası okunamadı ({md_path}): {exc}"

    if not pages:
        return (
            f"Uyarı: '{md_path.name}' dosyasında `<!-- SAYFA N -->` etiketi bulunamadı. "
            "Dosya sayfa etiketli formatta olmayabilir."
        )

    found_sections: list[str] = []
    missing_pages: list[int] = []
    seen: set[int] = set()

    for page_no in sayfalar:
        if page_no in seen:
            continue
        seen.add(page_no)
        if page_no in pages:
            found_sections.append(f"<!-- SAYFA {page_no} -->\n\n{pages[page_no]}")
        else:
            missing_pages.append(page_no)

    parts: list[str] = []
    if missing_pages:
        parts.append(
            f"Uyarı: İstenen şu sayfa(lar) bulunamadı: {missing_pages}. "
            f"Mevcut sayfalar: {available_order[0]}–{available_order[-1]}."
        )
    if found_sections:
        parts.append("\n\n".join(found_sections))

    return "\n\n".join(parts) if parts else "Uyarı: İstenen sayfalardan hiçbiri bulunamadı."


@mcp.tool()
def tablo_kirp(
    pdf_yolu: str,
    sayfalar: list[int],
    cikti_klasoru: str,
    dpi: int = 250,
) -> list[dict[str, Any]]:
    """PDF sayfalarındaki APA/akademik tabloları tespit edip yüksek çözünürlüklü PNG dosyaları olarak kaydeder."""
    pdf_path = Path(pdf_yolu).expanduser()
    if not pdf_path.exists() or not pdf_path.is_file():
        return [{"hata": f"PDF dosyası bulunamadı: {pdf_path}"}]

    if not sayfalar:
        return [{"uyari": "Tablo aranacak sayfa listesi boş gönderildi."}]

    out_dir = Path(cikti_klasoru).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    effective_dpi = max(72, min(600, int(dpi)))
    zoom = effective_dpi / 72.0
    matrix = pymupdf.Matrix(zoom, zoom)
    padding_pt = 10.0

    results: list[dict[str, Any]] = []
    pages_without_tables: list[int] = []

    try:
        doc = pymupdf.open(str(pdf_path))
    except Exception as exc:  # noqa: BLE001
        return [{"hata": f"PDF açılamadı ({pdf_path}): {exc}"}]

    try:
        total_pages = len(doc)
        for page_no in sayfalar:
            if page_no < 1 or page_no > total_pages:
                results.append(
                    {
                        "sayfa": page_no,
                        "uyari": f"Geçersiz sayfa numarası (1–{total_pages} aralığında olmalı).",
                    }
                )
                continue

            page = doc[page_no - 1]
            # APA dikey çizgisiz tablolar için vertical_strategy="text", horizontal_strategy="lines"
            table_finder = page.find_tables(
                vertical_strategy="text",
                horizontal_strategy="lines",
            )
            tables = list(getattr(table_finder, "tables", []) or [])

            if not tables:
                pages_without_tables.append(page_no)
                continue

            page_rect = page.rect
            for tbl_idx, table in enumerate(tables, start=1):
                raw_bbox = pymupdf.Rect(table.bbox)
                clip_rect = pymupdf.Rect(
                    max(page_rect.x0, raw_bbox.x0 - padding_pt),
                    max(page_rect.y0, raw_bbox.y0 - padding_pt),
                    min(page_rect.x1, raw_bbox.x1 + padding_pt),
                    min(page_rect.y1, raw_bbox.y1 + padding_pt),
                )
                pix = page.get_pixmap(matrix=matrix, clip=clip_rect, alpha=False)
                out_file = (out_dir / f"sayfa_{page_no}_tablo_{tbl_idx}.png").resolve()
                pix.save(str(out_file))
                results.append(
                    {
                        "sayfa": page_no,
                        "tablo_no": tbl_idx,
                        "gorsel_yolu": str(out_file),
                    }
                )
    finally:
        doc.close()

    if pages_without_tables:
        results.append(
            {
                "uyari": (
                    f"Şu sayfalarda otomatik tablo algılanamadı: {pages_without_tables}. "
                    "Bölünmüş/karmaşık tablo veya grafikler için yedek olarak `sayfa_bolgesi_kirp` aracını kullanabilirsiniz."
                ),
                "tablo_bulunamayan_sayfalar": pages_without_tables,
                "onerilen_arac": "sayfa_bolgesi_kirp",
            }
        )

    return results


@mcp.tool()
def sayfa_bolgesi_kirp(
    pdf_yolu: str,
    sayfa: int,
    ust_yuzde: float,
    alt_yuzde: float,
    cikti_klasoru: str,
    dpi: int = 250,
) -> str:
    """Belirtilen PDF sayfasının ust_yuzde–alt_yuzde dikey bölgesini yüksek çözünürlüklü PNG olarak kırpar."""
    pdf_path = Path(pdf_yolu).expanduser()
    if not pdf_path.exists() or not pdf_path.is_file():
        return f"Hata: PDF dosyası bulunamadı: {pdf_path}"

    if not (0.0 <= ust_yuzde < alt_yuzde <= 1.0):
        return (
            f"Hata: Yüzde değerleri geçersiz (ust_yuzde={ust_yuzde}, alt_yuzde={alt_yuzde}). "
            "0.0 <= ust_yuzde < alt_yuzde <= 1.0 olmalıdır."
        )

    out_dir = Path(cikti_klasoru).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    effective_dpi = max(72, min(600, int(dpi)))
    zoom = effective_dpi / 72.0
    matrix = pymupdf.Matrix(zoom, zoom)

    try:
        doc = pymupdf.open(str(pdf_path))
    except Exception as exc:  # noqa: BLE001
        return f"Hata: PDF açılamadı ({pdf_path}): {exc}"

    try:
        if sayfa < 1 or sayfa > len(doc):
            return f"Hata: Geçersiz sayfa numarası {sayfa} (1–{len(doc)} aralığında olmalı)."

        page = doc[sayfa - 1]
        rect = page.rect
        y0 = rect.y0 + rect.height * ust_yuzde
        y1 = rect.y0 + rect.height * alt_yuzde
        clip_rect = pymupdf.Rect(rect.x0, y0, rect.x1, y1)

        pix = page.get_pixmap(matrix=matrix, clip=clip_rect, alpha=False)
        out_name = f"sayfa_{sayfa}_bolge_{int(ust_yuzde * 100)}_{int(alt_yuzde * 100)}.png"
        out_file = (out_dir / out_name).resolve()
        pix.save(str(out_file))
        return str(out_file)
    finally:
        doc.close()


@mcp.tool()
def kunye_ve_kaynakca_oku(md_yolu: str) -> dict[str, Any]:
    """Makalenin toplam sayfa sayısını, 1. sayfa künye içeriğini ve sonlardaki kaynakça sayfalarını döndürür."""
    md_path = Path(md_yolu).expanduser()
    if not md_path.exists() or not md_path.is_file():
        return {"hata": f"Markdown dosyası bulunamadı: {md_path}"}

    try:
        pages, order = _parse_pages_from_markdown(md_path)
    except OSError as exc:
        return {"hata": f"Markdown dosyası okunamadı ({md_path}): {exc}"}

    if not pages:
        return {"uyari": f"'{md_path.name}' dosyasında `<!-- SAYFA N -->` etiketi bulunamadı."}

    first_page_no = order[0]
    first_page_text = pages[first_page_no]

    # References / Bibliography / Kaynakça başlığının geçtiği sayfayı bul (makale sonundaki bölüm)
    ref_start_idx: int | None = None
    matching_indices = [
        idx for idx, p_no in enumerate(order) if _REFERENCE_HEADING_RE.search(pages[p_no])
    ]
    if matching_indices:
        # Son yarındaki ilk eşleşme (içindekiler vb. varsa atlamak için), yoksa son eşleşme
        midpoint = len(order) // 2
        later_matches = [idx for idx in matching_indices if idx >= midpoint]
        ref_start_idx = later_matches[0] if later_matches else matching_indices[-1]

    kaynakca_sayfalari: list[dict[str, Any]] = []
    if ref_start_idx is not None:
        for p_no in order[ref_start_idx:]:
            kaynakca_sayfalari.append({"sayfa": p_no, "icerik": pages[p_no]})

    return {
        "dosya_yolu": str(md_path.resolve()),
        "toplam_sayfa": len(order),
        "ilk_sayfa_no": first_page_no,
        "ilk_sayfa_icerigi": first_page_text,
        "kaynakca_sayfalari": kaynakca_sayfalari,
        "kaynakca_bulundu": bool(kaynakca_sayfalari),
    }


def _split_bullets_for_overflow(maddeler: list[str]) -> list[list[str]]:
    """Madde listesini taşma koruması için maks 5-6 madde veya 600 karakterlik gruplara böler."""
    clean_items = [str(m).strip() for m in maddeler if str(m).strip()]
    if not clean_items:
        return [[]]

    groups: list[list[str]] = []
    current_group: list[str] = []
    current_chars = 0

    for item in clean_items:
        would_exceed_count = len(current_group) >= MAX_BULLETS_PER_SLIDE
        would_exceed_chars = current_group and (current_chars + len(item) > MAX_CHARS_PER_SLIDE)
        if would_exceed_count or would_exceed_chars:
            groups.append(current_group)
            current_group = []
            current_chars = 0
        current_group.append(item)
        current_chars += len(item)

    if current_group:
        groups.append(current_group)
    return groups


def _style_slide_header(slide: Any, title_text: str) -> None:
    """Slayt üstüne koyu lacivert akademik başlık şeridi ve başlık metni ekler."""
    header_bar = slide.shapes.add_shape(
        1,  # MSO_SHAPE.RECTANGLE
        Inches(0),
        Inches(0),
        Inches(13.333),
        Inches(1.15),
    )
    header_bar.fill.solid()
    header_bar.fill.fore_color.rgb = RGBColor(15, 23, 42)
    header_bar.line.fill.background()

    accent_line = slide.shapes.add_shape(
        1,
        Inches(0),
        Inches(1.15),
        Inches(13.333),
        Inches(0.06),
    )
    accent_line.fill.solid()
    accent_line.fill.fore_color.rgb = RGBColor(37, 99, 235)
    accent_line.line.fill.background()

    title_box = slide.shapes.add_textbox(Inches(0.6), Inches(0.18), Inches(12.1), Inches(0.85))
    tf = title_box.text_frame
    tf.word_wrap = True
    p = tf.paragraphs[0]
    p.text = title_text
    p.font.name = "Calibri"
    p.font.size = Pt(24)
    p.font.bold = True
    p.font.color.rgb = RGBColor(248, 250, 252)


def _add_bullets_textbox(
    slide: Any,
    maddeler: list[str],
    left: float,
    top: float,
    width: float,
    height: float,
    font_pt: int = 16,
) -> None:
    """Belirtilen koordinatlara taşma kontrollü madde işaretli metin kutusu ekler."""
    box = slide.shapes.add_textbox(Inches(left), Inches(top), Inches(width), Inches(height))
    tf = box.text_frame
    tf.word_wrap = True

    for idx, item in enumerate(maddeler):
        p = tf.paragraphs[0] if idx == 0 else tf.add_paragraph()
        p.text = f"•  {item}"
        p.font.name = "Calibri"
        p.font.size = Pt(font_pt)
        p.font.color.rgb = RGBColor(30, 41, 59)
        p.space_after = Pt(10)


def _add_image_preserving_aspect(
    slide: Any,
    image_path: Path,
    box_left: float,
    box_top: float,
    box_width: float,
    box_height: float,
) -> None:
    """Görseli en-boy oranını bozmadan hedef kutu içine ortalayarak yerleştirir."""
    with Image.open(image_path) as img:
        img_w, img_h = img.size

    if img_w <= 0 or img_h <= 0:
        return

    scale = min(box_width / img_w, box_height / img_h)
    target_w = img_w * scale
    target_h = img_h * scale
    offset_x = box_left + (box_width - target_w) / 2.0
    offset_y = box_top + (box_height - target_h) / 2.0

    slide.shapes.add_picture(
        str(image_path),
        Inches(offset_x),
        Inches(offset_y),
        width=Inches(target_w),
        height=Inches(target_h),
    )


@mcp.tool()
def pptx_olustur(
    cikti_yolu: str,
    sunum_basligi: str,
    alt_baslik: str,
    slaytlar: list[dict[str, Any]],
    kaynakcalar: list[str],
    kaynakca_formati: str = "APA 7",
) -> str:
    """16:9 widescreen, otomatik taşma korumalı ve kaynakça sayfalamalı akademik PowerPoint (.pptx) üretir."""
    out_path = Path(cikti_yolu).expanduser().resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)

    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    blank_layout = prs.slide_layouts[6]

    # Slayt 1: Kapak Slaydı
    cover_slide = prs.slides.add_slide(blank_layout)
    bg = cover_slide.shapes.add_shape(1, Inches(0), Inches(0), Inches(13.333), Inches(7.5))
    bg.fill.solid()
    bg.fill.fore_color.rgb = RGBColor(15, 23, 42)
    bg.line.fill.background()

    accent = cover_slide.shapes.add_shape(1, Inches(0.8), Inches(2.2), Inches(1.4), Inches(0.1))
    accent.fill.solid()
    accent.fill.fore_color.rgb = RGBColor(59, 130, 246)
    accent.line.fill.background()

    title_box = cover_slide.shapes.add_textbox(Inches(0.8), Inches(2.5), Inches(11.7), Inches(2.2))
    tf = title_box.text_frame
    tf.word_wrap = True
    p_title = tf.paragraphs[0]
    p_title.text = sunum_basligi
    p_title.font.name = "Calibri"
    p_title.font.size = Pt(34)
    p_title.font.bold = True
    p_title.font.color.rgb = RGBColor(248, 250, 252)

    sub_box = cover_slide.shapes.add_textbox(Inches(0.8), Inches(4.8), Inches(11.7), Inches(1.4))
    sub_tf = sub_box.text_frame
    sub_tf.word_wrap = True
    p_sub = sub_tf.paragraphs[0]
    p_sub.text = alt_baslik
    p_sub.font.name = "Calibri"
    p_sub.font.size = Pt(18)
    p_sub.font.color.rgb = RGBColor(148, 163, 184)

    # İçerik Slaytları (Taşma korumalı otomatik sayfalama)
    for item in slaytlar:
        baslik = str(item.get("baslik", "Başlıksız Slayt"))
        maddeler = list(item.get("maddeler", []) or [])
        gorsel_raw = item.get("gorsel_yolu")
        notlar = str(item.get("notlar", "") or "").strip()

        gorsel_path: Path | None = None
        if gorsel_raw:
            candidate = Path(str(gorsel_raw)).expanduser()
            if candidate.exists() and candidate.is_file():
                gorsel_path = candidate

        bullet_groups = _split_bullets_for_overflow(maddeler)
        for grp_idx, grp_bullets in enumerate(bullet_groups):
            slide = prs.slides.add_slide(blank_layout)
            slide_title = baslik if grp_idx == 0 else f"{baslik} (devam)"
            _style_slide_header(slide, slide_title)

            # Görsel varsa yalnızca ilk alt slaytta sağ tarafta göster (en-boy oranı korunur)
            has_image_here = gorsel_path is not None and grp_idx == 0
            if has_image_here and gorsel_path is not None:
                if grp_bullets:
                    _add_bullets_textbox(
                        slide,
                        grp_bullets,
                        left=0.6,
                        top=1.5,
                        width=5.9,
                        height=5.4,
                        font_pt=15,
                    )
                _add_image_preserving_aspect(
                    slide,
                    gorsel_path,
                    box_left=6.75,
                    box_top=1.5,
                    box_width=6.0,
                    box_height=5.4,
                )
            else:
                if grp_bullets:
                    _add_bullets_textbox(
                        slide,
                        grp_bullets,
                        left=0.7,
                        top=1.5,
                        width=11.9,
                        height=5.4,
                        font_pt=16,
                    )

            if notlar and grp_idx == 0:
                slide.notes_slide.notes_text_frame.text = notlar

    # Son Slayt(lar): Kaynakça Sayfalama (Slayt başına maks 6 kaynak, 12pt-14pt font)
    clean_refs = [str(r).strip() for r in kaynakcalar if str(r).strip()]
    if clean_refs:
        total_ref_pages = math.ceil(len(clean_refs) / MAX_REFS_PER_SLIDE)
        for page_idx in range(total_ref_pages):
            start = page_idx * MAX_REFS_PER_SLIDE
            batch = clean_refs[start : start + MAX_REFS_PER_SLIDE]

            ref_slide = prs.slides.add_slide(blank_layout)
            if total_ref_pages == 1:
                ref_title = f"Kaynakça ({kaynakca_formati})"
            else:
                ref_title = f"Kaynakça ({kaynakca_formati} - {page_idx + 1}/{total_ref_pages})"

            _style_slide_header(ref_slide, ref_title)

            ref_box = ref_slide.shapes.add_textbox(
                Inches(0.7), Inches(1.45), Inches(11.9), Inches(5.6)
            )
            rtf = ref_box.text_frame
            rtf.word_wrap = True

            for r_idx, ref_entry in enumerate(batch):
                p = rtf.paragraphs[0] if r_idx == 0 else rtf.add_paragraph()
                p.text = ref_entry
                p.alignment = PP_ALIGN.LEFT
                p.font.name = "Calibri"
                p.font.size = Pt(13)  # 12pt-14pt aralığında sabit
                p.font.color.rgb = RGBColor(30, 41, 59)
                p.space_after = Pt(11)

    prs.save(str(out_path))
    return str(out_path)


def main() -> None:
    """FastMCP sunucusunu stdio transport üzerinden başlatır."""
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
