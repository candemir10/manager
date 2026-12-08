"""Gemini API (`google-genai`) tabanlı, rate-limit ve checkpoint destekli akademik çeviri motoru."""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from google import genai
from google.genai import errors as genai_errors
from google.genai import types

from src.core.chunker import Chunk

LogCallback = Callable[[str], None]
ProgressCallback = Callable[[int, int, str], None]

RETRY_BACKOFF_SECONDS = (30, 60, 120, 240, 480)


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


def build_system_instruction(
    preserve_english_terms: bool = True,
    custom_glossary: str = "",
) -> str:
    """Akademik psikoloji/istatistik çevirisi için Gemini sistem talimatını oluşturur."""
    rules = [
        "Sen psikoloji ve istatistik alanlarında uzmanlaşmış profesyonel bir akademik çevirmensin.",
        "Sana verilen İngilizce akademik makale parçasını akıcı, bilimsel ve akademik Türkçeye çevir.",
        "Tüm Markdown biçimlendirmesini (başlıklar #, ##, ###, listeler, kalın/italik vurgular ve ÖZELLİKLE Markdown tabloları |...|) birebir koru.",
        "Metindeki `<!-- SAYFA X -->` HTML yorum etiketlerini ASLA silme, değiştirme, çevirme veya yerini oynatma; oldukları yerde ve birebir aynı biçimde bırak.",
        "Psikoloji ve istatistik terminolojisine sadık kal; APA formatını, istatistiksel kısaltmaları (p, SD, M, N, n, df, F, t, r, β, CI, ANOVA, MANOVA, SEM) ve metin içi atıf biçimlerini bozma.",
        "Yalnızca çevrilmiş Markdown metnini döndür; başına veya sonuna açıklama, giriş/çıkış cümlesi ya da kod bloğu çiti ekleme.",
    ]

    if preserve_english_terms:
        rules.append(
            "Önemli psikoloji ve istatistik terimlerinin İngilizce orijinalini metindeki ilk geçişlerinde "
            "Türkçe karşılığının yanında parantez içinde ver "
            "(örneğin: öz-yeterlik (self-efficacy), bilişsel çelişki (cognitive dissonance))."
        )

    glossary_clean = custom_glossary.strip()
    if glossary_clean:
        rules.append(f"Özel Alan / Terim Sözlüğü ve Kullanıcı Notları:\n{glossary_clean}")

    return "\n\n".join(rules)


def get_checkpoint_path(output_dir: str | Path, pdf_stem: str) -> Path:
    """Hedef klasördeki gizli checkpoint JSON dosyasının yolunu döndürür."""
    return Path(output_dir).expanduser().resolve() / f".{pdf_stem}_checkpoint.json"


def _load_checkpoint(checkpoint_path: Path) -> dict[int, str]:
    """Varsa önceki checkpoint dosyasından tamamlanan parça çevirilerini yükler."""
    if not checkpoint_path.exists():
        return {}
    try:
        payload = json.loads(checkpoint_path.read_text(encoding="utf-8"))
        raw_map = payload.get("completed_chunks", {})
        return {int(k): str(v) for k, v in raw_map.items()}
    except (OSError, json.JSONDecodeError, ValueError, TypeError):
        return {}


def _save_checkpoint(
    checkpoint_path: Path,
    pdf_stem: str,
    model: str,
    total_chunks: int,
    completed: dict[int, str],
) -> None:
    """Her parça sonrası checkpoint dosyasını günceller."""
    checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "pdf_stem": pdf_stem,
        "model": model,
        "total_chunks": total_chunks,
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


def translate_chunks(
    chunks: list[Chunk],
    api_key: str,
    model: str,
    output_dir: str | Path,
    pdf_stem: str,
    delay_seconds: int = 12,
    preserve_english_terms: bool = True,
    custom_glossary: str = "",
    cancel_event: threading.Event | None = None,
    log_callback: LogCallback | None = None,
    progress_callback: ProgressCallback | None = None,
) -> TranslationResult:
    """Tüm metin parçalarını rate-limit, retry ve checkpoint korumasıyla Türkçeye çevirir."""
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

    completed_map = _load_checkpoint(checkpoint_path)
    resumed_count = sum(1 for c in chunks if c.index in completed_map)
    if resumed_count > 0:
        _log(
            f"Checkpoint bulundu ({checkpoint_path.name}): "
            f"{resumed_count}/{len(chunks)} parça zaten çevrilmiş, kaldığı yerden devam ediliyor."
        )

    system_instruction = build_system_instruction(
        preserve_english_terms=preserve_english_terms,
        custom_glossary=custom_glossary,
    )
    client = genai.Client(api_key=api_key.strip())
    gen_config = types.GenerateContentConfig(
        system_instruction=system_instruction,
        temperature=0.2,
    )

    total = len(chunks)
    pending_indices = [c.index for c in chunks if c.index not in completed_map]

    for pos_in_pending, chunk in enumerate(chunks):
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

        translated_text = ""
        last_error: Exception | None = None

        for attempt in range(len(RETRY_BACKOFF_SECONDS) + 1):
            if cancel_event is not None and cancel_event.is_set():
                raise TranslationCancelledError("Çeviri kullanıcı tarafından duraklatıldı/iptal edildi.")
            try:
                response = client.models.generate_content(
                    model=model,
                    contents=chunk.text,
                    config=gen_config,
                )
                candidate = (response.text or "").strip()
                if not candidate:
                    raise RuntimeError("Gemini API boş yanıt döndürdü.")
                translated_text = candidate
                last_error = None
                break
            except TranslationCancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                if attempt < len(RETRY_BACKOFF_SECONDS) and _is_retryable_error(exc):
                    wait_sec = RETRY_BACKOFF_SECONDS[attempt]
                    _log(
                        f"API kota/geçici hata (429/ağ) - Parça {chunk.index + 1}: {exc}. "
                        f"{wait_sec} saniye bekleniyor (Deneme {attempt + 1}/{len(RETRY_BACKOFF_SECONDS)})..."
                    )
                    _interruptible_sleep(wait_sec, cancel_event)
                else:
                    break

        if last_error is not None:
            _save_checkpoint(checkpoint_path, pdf_stem, model, total, completed_map)
            raise RuntimeError(
                f"Parça {chunk.index + 1}/{total} çevrilemedi (checkpoint korundu): {last_error}"
            ) from last_error

        completed_map[chunk.index] = translated_text
        _save_checkpoint(checkpoint_path, pdf_stem, model, total, completed_map)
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
    )
