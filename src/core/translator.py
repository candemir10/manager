"""Gemini API (`google-genai`) tabanlı, rate-limit, ön-tarama, bağlam ve checkpoint destekli akademik çeviri motoru."""

from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Sequence

from google import genai
from google.genai import errors as genai_errors
from google.genai import types

from src.core.chunker import Chunk

LogCallback = Callable[[str], None]
ProgressCallback = Callable[[int, int, str], None]

RETRY_BACKOFF_SECONDS = (30, 60, 120, 240, 480)
TRANSLATION_TEMPERATURE = 0.15
CORE_TERMS_LIMIT = 15

_PAGE_TAG_RE = re.compile(r"<!--\s*SAYFA\s+(\d+)\s*-->")
_TABLE_SEP_RE = re.compile(r"^\s*\|?(?:\s*:?-{2,}:?\s*\|)+\s*$")
_SENTENCE_BOUNDARY_RE = re.compile(
    r"(?<!\b[A-Za-z]\.)(?<!\bet\sal)(?<!\be\.g)(?<!\bi\.e)(?<!\bFig)(?<!\bDr)(?<!\bVol)(?<!\bNo)(?<=[.!?])\s+(?=[\"'(A-ZÇĞİÖŞÜ0-9])"
)


class TranslationCancelledError(Exception):
    """Kullanıcı çeviri işlemini duraklattığında veya iptal ettiğinde fırlatılır."""


@dataclass(frozen=True)
class TranslationResult:
    """Tamamlanan çeviri oturumu sonucu."""

    translated_markdown: str
    completed_chunks: int
    total_chunks: int
    resumed_from_checkpoint: int
    checkpoint_path: Path
    extracted_terms: tuple[str, ...] = ()
    bilingual_markdown: str = ""


def build_system_instruction(
    preserve_english_terms: bool = True,
    custom_glossary: str = "",
    extracted_terms: Sequence[str] | None = None,
) -> str:
    """Akademik psikoloji/istatistik çevirisi için Gemini sistem talimatını oluşturur."""
    rules = [
        "Sen psikoloji ve istatistik alanlarında uzmanlaşmış profesyonel bir akademik çevirmensin.",
        "Sana verilen İngilizce akademik makale parçasını akıcı, bilimsel ve akademik Türkçeye çevir.",
        (
            "Türkçeye özgü doğal, akıcı bir akademik ve bilimsel edilgen üslup kullan "
            "('...incelenmiştir', '...gözlemlenmiştir', '...bulgulanmıştır', '...değerlendirilmiştir', "
            "'...ortaya konmuştur' gibi); İngilizce edilgen yapıların birebir ve yapay aktarımından kaçın."
        ),
        "Tüm Markdown biçimlendirmesini (başlıklar #, ##, ###, listeler, kalın/italik vurgular ve ÖZELLİKLE Markdown tabloları |...|) birebir koru.",
        "Metindeki `<!-- SAYFA X -->` HTML yorum etiketlerini ASLA silme, değiştirme, çevirme veya yerini oynatma; oldukları yerde ve birebir aynı biçimde bırak.",
        (
            "Metinde 'References', 'Bibliography' veya 'Kaynakça' başlığı altında yer alan tüm kaynakça "
            "satırlarını ve bibliyografik kayıtları (yazar adları, yıl, eser/makale başlığı, dergi, cilt, sayfa, "
            "DOI/URL) HİÇ ÇEVİRMEDEN orijinal dili ve biçimiyle birebir koru."
        ),
        "Psikoloji ve istatistik terminolojisine sadık kal; APA formatını, istatistiksel kısaltmaları (p, SD, M, N, n, df, F, t, r, β, CI, ANOVA, MANOVA, SEM) ve metin içi atıf biçimlerini bozma.",
        (
            "İstemde `[SALT OKUNUR BAĞLAM REFERANSI ...]` bölümü yer alıyorsa, içindeki önceki parçanın son 2 cümlesini "
            "(hem EN hem TR halini) yalnızca üslup, zamir ve terminoloji tutarlılığını sürdürmek için referans al; "
            "bu referans bölümünü çıktına ASLA ekleme, yalnızca `[ÇEVRİLECEK METİN]` altındaki metni çevirip döndür."
        ),
        "Yalnızca çevrilmiş Markdown metnini döndür; başına veya sonuna açıklama, giriş/çıkış cümlesi ya da kod bloğu çiti ekleme.",
    ]

    if preserve_english_terms:
        rules.append(
            "Önemli psikoloji ve istatistik terimlerinin İngilizce orijinalini metindeki ilk geçişlerinde "
            "Türkçe karşılığının yanında parantez içinde ver "
            "(örneğin: öz-yeterlik (self-efficacy), bilişsel çelişki (cognitive dissonance))."
        )

    cleaned_extracted = [t.strip() for t in (extracted_terms or []) if str(t).strip()]
    if cleaned_extracted:
        terms_block = "\n".join(f"- {term}" for term in cleaned_extracted)
        rules.append(
            "Makalenin ilk 2 sayfasından otomatik çıkarılan ve tüm metin boyunca birebir "
            f"tutarlı kullanılması zorunlu temel psikoloji terimleri:\n{terms_block}"
        )

    glossary_clean = custom_glossary.strip()
    if glossary_clean:
        rules.append(f"Özel Alan / Terim Sözlüğü ve Kullanıcı Notları:\n{glossary_clean}")

    return "\n\n".join(rules)


def extract_first_pages_text(chunks: Sequence[Chunk], max_pages: int = 2, max_chars: int = 7500) -> str:
    """Ön-tarama için ilk 2 sayfanın (Abstract/Giriş) metnini birleştirir."""
    collected: list[str] = []
    for chunk in chunks:
        if chunk.pages and all(p > max_pages for p in chunk.pages):
            break
        collected.append(chunk.text)
        if chunk.pages and any(p > max_pages for p in chunk.pages):
            break

    combined = "\n\n".join(collected) if collected else (chunks[0].text if chunks else "")
    cutoff_match = re.search(rf"<!--\s*SAYFA\s+{max_pages + 1}\s*-->", combined)
    if cutoff_match:
        combined = combined[: cutoff_match.start()]

    cleaned = _PAGE_TAG_RE.sub("", combined).strip()
    if len(cleaned) > max_chars:
        cleaned = cleaned[:max_chars].rstrip()
    return cleaned


def _parse_extracted_terms(raw_text: str, limit: int = CORE_TERMS_LIMIT) -> list[str]:
    """Ön-tarama yanıtından en fazla `limit` adet temiz terim eşleşmesi ayrıştırır."""
    terms: list[str] = []
    for line in raw_text.splitlines():
        cleaned = re.sub(r"^\s*(?:\d+[.)]|[-*•])\s*", "", line).strip()
        if not cleaned:
            continue
        terms.append(cleaned)
        if len(terms) >= limit:
            break
    return terms


def _extract_last_sentences(text: str, count: int = 2) -> str:
    """Metindeki sayfa etiketlerini ayıklayıp son `count` (varsayılan 2) cümleyi döndürür."""
    without_tags = _PAGE_TAG_RE.sub("", text)
    filtered_lines = [
        ln.strip()
        for ln in without_tags.splitlines()
        if ln.strip() and not _TABLE_SEP_RE.match(ln)
    ]
    if not filtered_lines:
        return ""

    collapsed = " ".join(filtered_lines)
    sentences = [s.strip() for s in _SENTENCE_BOUNDARY_RE.split(collapsed) if s.strip()]
    if len(sentences) >= count:
        return " ".join(sentences[-count:])
    if sentences:
        return " ".join(sentences)
    return " ".join(filtered_lines[-count:])


def _build_chunk_prompt(
    chunk_text: str,
    prev_en_text: str | None = None,
    prev_tr_text: str | None = None,
) -> str:
    """Önceki parçanın son 2 cümlesini (EN ve TR) salt okunur bağlam olarak isteme ekler."""
    if not prev_en_text or not prev_tr_text:
        return chunk_text

    prev_en_tail = _extract_last_sentences(prev_en_text, count=2)
    prev_tr_tail = _extract_last_sentences(prev_tr_text, count=2)
    if not prev_en_tail or not prev_tr_tail:
        return chunk_text

    return (
        "[SALT OKUNUR BAĞLAM REFERANSI — ÇEVİRME, YALNIZCA TERMİNOLOJİ VE AKIŞ TUTARLILIĞI İÇİN KULLAN]\n"
        f"Önceki Parçanın Son 2 Cümlesi (EN):\n{prev_en_tail}\n\n"
        f"Önceki Parçanın Son 2 Cümlesi (TR):\n{prev_tr_tail}\n"
        "[/SALT OKUNUR BAĞLAM REFERANSI]\n\n"
        "[ÇEVRİLECEK METİN]\n"
        f"{chunk_text}"
    )


def _strip_prompt_echo(text: str) -> str:
    """Model yanlışlıkla `[ÇEVRİLECEK METİN]` işaretini döndürürse temizler."""
    cleaned = text.strip()
    if cleaned.startswith("[ÇEVRİLECEK METİN]"):
        cleaned = cleaned[len("[ÇEVRİLECEK METİN]") :].lstrip()
    return cleaned


def _split_markdown_blocks(text: str) -> list[str]:
    """Markdown metnini boş satır, sayfa etiketi, başlık ve tablo bloklarına ayırır."""
    blocks: list[str] = []
    lines = text.replace("\r\n", "\n").splitlines()
    i = 0
    n = len(lines)

    while i < n:
        ln = lines[i]
        if not ln.strip():
            i += 1
            continue

        if _PAGE_TAG_RE.match(ln.strip()):
            blocks.append(ln.strip())
            i += 1
            continue

        if ln.lstrip().startswith("|"):
            tbl: list[str] = []
            while i < n and lines[i].lstrip().startswith("|"):
                tbl.append(lines[i].rstrip())
                i += 1
            blocks.append("\n".join(tbl))
            continue

        if ln.lstrip().startswith("```"):
            code: list[str] = [ln.rstrip()]
            i += 1
            while i < n:
                code.append(lines[i].rstrip())
                if lines[i].lstrip().startswith("```"):
                    i += 1
                    break
                i += 1
            blocks.append("\n".join(code))
            continue

        if re.match(r"^\s{0,3}#{1,6}\s+\S", ln):
            blocks.append(ln.rstrip())
            i += 1
            continue

        para: list[str] = []
        while i < n:
            cur = lines[i]
            if (
                not cur.strip()
                or _PAGE_TAG_RE.match(cur.strip())
                or cur.lstrip().startswith("|")
                or cur.lstrip().startswith("```")
                or re.match(r"^\s{0,3}#{1,6}\s+\S", cur)
            ):
                break
            para.append(cur.rstrip())
            i += 1
        joined = "\n".join(para).strip()
        if joined:
            blocks.append(joined)

    return blocks


def build_bilingual_markdown(chunk_pairs: Sequence[tuple[str, str]]) -> str:
    """Parça çiftlerinden (EN, TR) paragraf düzeyinde iki dilli (Bilingual) Markdown üretir."""
    sections: list[str] = []

    for en_text, tr_text in chunk_pairs:
        en_raw_blocks = _split_markdown_blocks(en_text)
        tr_raw_blocks = _split_markdown_blocks(tr_text)

        # Sayfa işaretlerini koruyup içerik bloklarını hizala
        en_content = [b for b in en_raw_blocks if not _PAGE_TAG_RE.match(b)]
        tr_content = [b for b in tr_raw_blocks if not _PAGE_TAG_RE.match(b)]
        page_tags = [b for b in tr_raw_blocks if _PAGE_TAG_RE.match(b)]
        if not page_tags:
            page_tags = [b for b in en_raw_blocks if _PAGE_TAG_RE.match(b)]

        if page_tags:
            sections.extend(page_tags)

        if en_content and tr_content and len(en_content) == len(tr_content):
            for en_blk, tr_blk in zip(en_content, tr_content):
                if en_blk.strip() == tr_blk.strip():
                    sections.append(tr_blk)
                else:
                    sections.append(
                        "<!-- BILINGUAL_PAIR_START -->\n"
                        "<!-- BILINGUAL_EN -->\n"
                        f"{en_blk}\n"
                        "<!-- BILINGUAL_TR -->\n"
                        f"{tr_blk}\n"
                        "<!-- BILINGUAL_PAIR_END -->"
                    )
        else:
            en_joined = "\n\n".join(en_content).strip()
            tr_joined = "\n\n".join(tr_content).strip()
            if en_joined and tr_joined and en_joined != tr_joined:
                sections.append(
                    "<!-- BILINGUAL_PAIR_START -->\n"
                    "<!-- BILINGUAL_EN -->\n"
                    f"{en_joined}\n"
                    "<!-- BILINGUAL_TR -->\n"
                    f"{tr_joined}\n"
                    "<!-- BILINGUAL_PAIR_END -->"
                )
            elif tr_joined:
                sections.append(tr_joined)

    return "\n\n".join(sections).strip() + ("\n" if sections else "")


def get_checkpoint_path(output_dir: str | Path, pdf_stem: str) -> Path:
    """Hedef klasördeki gizli checkpoint JSON dosyasının yolunu döndürür."""
    return Path(output_dir).expanduser().resolve() / f".{pdf_stem}_checkpoint.json"


def _load_checkpoint(checkpoint_path: Path) -> tuple[dict[int, str], list[str]]:
    """Varsa önceki checkpoint dosyasından tamamlanan çevirileri ve çıkarılmış terimleri yükler."""
    if not checkpoint_path.exists():
        return {}, []
    try:
        payload = json.loads(checkpoint_path.read_text(encoding="utf-8"))
        raw_map = payload.get("completed_chunks", {})
        completed = {int(k): str(v) for k, v in raw_map.items()}
        raw_terms = payload.get("extracted_terms", [])
        terms = [str(t).strip() for t in raw_terms if str(t).strip()] if isinstance(raw_terms, list) else []
        return completed, terms
    except (OSError, json.JSONDecodeError, ValueError, TypeError):
        return {}, []


def _save_checkpoint(
    checkpoint_path: Path,
    pdf_stem: str,
    model: str,
    total_chunks: int,
    completed: dict[int, str],
    extracted_terms: Sequence[str] | None = None,
) -> None:
    """Her parça ve ön-tarama sonrası checkpoint dosyasını günceller."""
    checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "pdf_stem": pdf_stem,
        "model": model,
        "total_chunks": total_chunks,
        "extracted_terms": list(extracted_terms or []),
        "completed_chunks": {str(k): v for k, v in sorted(completed.items())},
    }
    checkpoint_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _is_retryable_error(exc: Exception) -> bool:
    """429 kota hatası veya geçici ağ/sunucu hatası olup olmadığını kontrol eder."""
    if isinstance(exc, genai_errors.APIError):
        code = getattr(exc, "code", None)
        if code in (429, 500, 502, 503, 504):
            return True
    if isinstance(exc, (TimeoutError, ConnectionError, OSError)):
        return True
    msg = str(exc).lower()
    retry_keywords = (
        "429",
        "resource_exhausted",
        "resource exhausted",
        "quota",
        "rate limit",
        "too many requests",
        "unavailable",
        "503",
        "500",
        "timed out",
        "connection reset",
    )
    return any(kw in msg for kw in retry_keywords)


def _interruptible_sleep(
    seconds: float,
    cancel_event: threading.Event | None,
) -> None:
    """İptal sinyali geldiğinde anında kesilebilen bekleme."""
    if seconds <= 0:
        return
    if cancel_event is None:
        time.sleep(seconds)
        return
    if cancel_event.wait(timeout=seconds):
        raise TranslationCancelledError("Çeviri kullanıcı tarafından duraklatıldı/iptal edildi.")


def _generate_with_retry(
    client: genai.Client,
    model: str,
    contents: str,
    gen_config: types.GenerateContentConfig,
    label: str,
    cancel_event: threading.Event | None,
    log_fn: LogCallback,
) -> str:
    """Gemini API çağrısını exponential backoff ve iptal desteğiyle yürütür."""
    last_error: Exception | None = None
    for attempt in range(len(RETRY_BACKOFF_SECONDS) + 1):
        if cancel_event is not None and cancel_event.is_set():
            raise TranslationCancelledError("Çeviri kullanıcı tarafından duraklatıldı/iptal edildi.")
        try:
            response = client.models.generate_content(
                model=model,
                contents=contents,
                config=gen_config,
            )
            candidate = (response.text or "").strip()
            if not candidate:
                raise RuntimeError("Gemini API boş yanıt döndürdü.")
            return candidate
        except TranslationCancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            if attempt < len(RETRY_BACKOFF_SECONDS) and _is_retryable_error(exc):
                wait_sec = RETRY_BACKOFF_SECONDS[attempt]
                log_fn(
                    f"API kota/geçici hata (429/ağ) - {label}: {exc}. "
                    f"{wait_sec} saniye bekleniyor (Deneme {attempt + 1}/{len(RETRY_BACKOFF_SECONDS)})..."
                )
                _interruptible_sleep(wait_sec, cancel_event)
            else:
                break

    assert last_error is not None
    raise last_error


def _extract_core_psychology_terms(
    client: genai.Client,
    model: str,
    chunks: Sequence[Chunk],
    cancel_event: threading.Event | None,
    log_fn: LogCallback,
) -> list[str]:
    """İlk 2 sayfadan (Abstract/Giriş) temel 15 psikoloji terimini ve Türkçe karşılıklarını çıkarır."""
    first_pages = extract_first_pages_text(chunks, max_pages=2)
    if not first_pages:
        return []

    prescan_prompt = (
        "Aşağıdaki akademik makalenin ilk 2 sayfasını (Abstract/Özet ve Giriş) incele ve "
        f"bu makalede geçen EN TEMEL {CORE_TERMS_LIMIT} psikoloji/istatistik terimini çıkar.\n"
        "Her satırda yalnızca `English Term -> Türkçe Akademik Karşılığı` biçiminde tam "
        f"{CORE_TERMS_LIMIT} madde döndür; başka açıklama yazma.\n\n"
        f"{first_pages}"
    )
    prescan_config = types.GenerateContentConfig(
        system_instruction=(
            "Sen psikoloji ve araştırma yöntemleri alanında uzman bir terminoloji editörüsün. "
            "Verilen metinden en kritik temel terimleri çıkarıp yerleşik Türkçe akademik karşılıklarıyla eşleştir."
        ),
        temperature=TRANSLATION_TEMPERATURE,
    )
    raw = _generate_with_retry(
        client=client,
        model=model,
        contents=prescan_prompt,
        gen_config=prescan_config,
        label="Ön-tarama (15 temel terim)",
        cancel_event=cancel_event,
        log_fn=log_fn,
    )
    return _parse_extracted_terms(raw, limit=CORE_TERMS_LIMIT)


def translate_chunks(
    chunks: list[Chunk],
    api_key: str,
    model: str,
    output_dir: str | Path,
    pdf_stem: str,
    delay_seconds: int = 12,
    preserve_english_terms: bool = True,
    custom_glossary: str = "",
    bilingual: bool = False,
    cancel_event: threading.Event | None = None,
    log_callback: LogCallback | None = None,
    progress_callback: ProgressCallback | None = None,
) -> TranslationResult:
    """Tüm metin parçalarını ön-tarama, bağlam penceresi, rate-limit ve checkpoint korumasıyla çevirir."""
    if not api_key or not api_key.strip():
        raise ValueError("Geçerli bir Gemini API anahtarı belirtilmedi.")
    if not chunks:
        raise ValueError("Çevrilecek metin parçası bulunamadı.")

    def _log(msg: str) -> None:
        if log_callback is not None:
            log_callback(msg)

    target_dir = Path(output_dir).expanduser().resolve()
    target_dir.mkdir(parents=True, exist_ok=True)
    checkpoint_path = get_checkpoint_path(target_dir, pdf_stem)

    completed_map, extracted_terms = _load_checkpoint(checkpoint_path)
    resumed_count = sum(1 for c in chunks if c.index in completed_map)
    if resumed_count > 0:
        _log(
            f"Checkpoint bulundu ({checkpoint_path.name}): "
            f"{resumed_count}/{len(chunks)} parça zaten çevrilmiş, kaldığı yerden devam ediliyor."
        )

    client = genai.Client(api_key=api_key.strip())
    total = len(chunks)
    pending_indices = [c.index for c in chunks if c.index not in completed_map]

    # Ön-tarama adımı: İlk 2 sayfadan 15 temel psikoloji terimini çıkar ve system_instruction içine sabitle
    if not extracted_terms and pending_indices:
        if cancel_event is not None and cancel_event.is_set():
            raise TranslationCancelledError("Çeviri kullanıcı tarafından duraklatıldı/iptal edildi.")
        _log("Ön-tarama: İlk 2 sayfadan (Abstract/Giriş) temel 15 psikoloji terimi çıkarılıyor...")
        if progress_callback is not None:
            progress_callback(len(completed_map), total, "Ön-tarama: Temel terimler çıkarılıyor...")
        try:
            extracted_terms = _extract_core_psychology_terms(
                client=client,
                model=model,
                chunks=chunks,
                cancel_event=cancel_event,
                log_fn=_log,
            )
            if extracted_terms:
                _log(f"Ön-tarama tamamlandı: {len(extracted_terms)} temel terim sistem talimatına sabitlendi.")
                _save_checkpoint(checkpoint_path, pdf_stem, model, total, completed_map, extracted_terms)
            else:
                _log("Uyarı: Ön-tarama terim listesi boş döndü; standart terim kurallarıyla devam ediliyor.")
        except TranslationCancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            _save_checkpoint(checkpoint_path, pdf_stem, model, total, completed_map, extracted_terms)
            raise RuntimeError(f"Ön-tarama adımı başarısız oldu: {exc}") from exc

        if delay_seconds > 0:
            _log(f"Ön-tarama sonrası limit koruması: {delay_seconds} saniye bekleniyor...")
            _interruptible_sleep(delay_seconds, cancel_event)
    elif extracted_terms:
        _log(f"Checkpoint'ten {len(extracted_terms)} sabitlenmiş makale terimi yüklendi.")

    system_instruction = build_system_instruction(
        preserve_english_terms=preserve_english_terms,
        custom_glossary=custom_glossary,
        extracted_terms=extracted_terms,
    )
    gen_config = types.GenerateContentConfig(
        system_instruction=system_instruction,
        temperature=TRANSLATION_TEMPERATURE,
    )

    for idx, chunk in enumerate(chunks):
        if cancel_event is not None and cancel_event.is_set():
            raise TranslationCancelledError("Çeviri kullanıcı tarafından duraklatıldı/iptal edildi.")

        if chunk.index in completed_map:
            if progress_callback is not None:
                progress_callback(
                    len(completed_map),
                    total,
                    f"Parça {chunk.index + 1} / {total} checkpoint'ten atlandı.",
                )
            continue

        page_info = (
            f"Sayfa {chunk.start_page}-{chunk.end_page}"
            if chunk.start_page and chunk.end_page and chunk.start_page != chunk.end_page
            else (f"Sayfa {chunk.start_page}" if chunk.start_page else "Sayfa ?")
        )
        _log(
            f"Parça {chunk.index + 1}/{total} çevriliyor "
            f"({page_info}, {len(chunk.text)} karakter)..."
        )
        if progress_callback is not None:
            progress_callback(
                len(completed_map),
                total,
                f"Parça {chunk.index + 1} / {total} çevriliyor...",
            )

        # Bir önceki parçanın son 2 cümlesini (hem EN hem TR) salt okunur bağlam olarak ekle
        prev_en_text: str | None = None
        prev_tr_text: str | None = None
        if idx > 0:
            prev_chunk = chunks[idx - 1]
            if prev_chunk.index in completed_map:
                prev_en_text = prev_chunk.text
                prev_tr_text = completed_map[prev_chunk.index]

        prompt_contents = _build_chunk_prompt(
            chunk_text=chunk.text,
            prev_en_text=prev_en_text,
            prev_tr_text=prev_tr_text,
        )

        try:
            raw_translation = _generate_with_retry(
                client=client,
                model=model,
                contents=prompt_contents,
                gen_config=gen_config,
                label=f"Parça {chunk.index + 1}",
                cancel_event=cancel_event,
                log_fn=_log,
            )
            translated_text = _strip_prompt_echo(raw_translation)
        except TranslationCancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            _save_checkpoint(checkpoint_path, pdf_stem, model, total, completed_map, extracted_terms)
            raise RuntimeError(
                f"Parça {chunk.index + 1}/{total} çevrilemedi (checkpoint korundu): {exc}"
            ) from exc

        completed_map[chunk.index] = translated_text
        _save_checkpoint(checkpoint_path, pdf_stem, model, total, completed_map, extracted_terms)
        _log(f"Parça {chunk.index + 1}/{total} tamamlandı ve checkpoint'e kaydedildi.")

        if progress_callback is not None:
            progress_callback(
                len(completed_map),
                total,
                f"Parça {chunk.index + 1} / {total} tamamlandı.",
            )

        # Son parça değilse bekleme süresi uygula
        is_last_pending = chunk.index == pending_indices[-1]
        if not is_last_pending and delay_seconds > 0:
            _log(f"Ücretsiz katman limit koruması: {delay_seconds} saniye bekleniyor...")
            _interruptible_sleep(delay_seconds, cancel_event)

    ordered_parts = [completed_map[c.index] for c in chunks]
    final_markdown = "\n\n".join(ordered_parts).strip() + "\n"
    bilingual_md = ""
    if bilingual:
        chunk_pairs = [(c.text, completed_map[c.index]) for c in chunks]
        bilingual_md = build_bilingual_markdown(chunk_pairs)

    # Tüm parçalar başarıyla bittiğinde checkpoint dosyasını temizle
    if checkpoint_path.exists():
        try:
            checkpoint_path.unlink()
            _log(f"Tüm parçalar tamamlandı; geçici checkpoint temizlendi ({checkpoint_path.name}).")
        except OSError as exc:
            _log(f"Uyarı: Checkpoint dosyası silinemedi ({checkpoint_path.name}): {exc}")

    return TranslationResult(
        translated_markdown=final_markdown,
        completed_chunks=len(chunks),
        total_chunks=total,
        resumed_from_checkpoint=resumed_count,
        checkpoint_path=checkpoint_path,
        extracted_terms=tuple(extracted_terms),
        bilingual_markdown=bilingual_md,
    )
