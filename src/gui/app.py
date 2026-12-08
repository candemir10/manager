"""Akademik PDF Çeviri Masaüstü Uygulaması (CustomTkinter GUI)."""

from __future__ import annotations

import math
import sys
import threading
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox

# Doğrudan `python src/gui/app.py` veya PyInstaller entrypoint olarak çalıştırmada `src` importlarını koru
if __package__ in (None, "") and not getattr(sys, "frozen", False):
    _project_root = Path(__file__).resolve().parent.parent.parent
    if str(_project_root) not in sys.path:
        sys.path.insert(0, str(_project_root))

import customtkinter as ctk

from src.config import AppConfig, DEFAULT_DELAY_SECONDS, DEFAULT_MODEL, load_config, save_config
from src.core.chunker import Chunk, chunk_markdown
from src.core.pdf_exporter import export_translation
from src.core.pdf_extractor import extract_pdf_to_markdown
from src.core.translator import (
    TranslationCancelledError,
    get_checkpoint_path,
    translate_chunks,
)

AVAILABLE_MODELS = [
    "gemini-2.5-flash",
    "gemini-2.5-flash-lite",
    "gemini-2.5-pro",
    "gemini-2.0-flash",
]


class AcademicTranslatorApp(ctk.CTk):
    """Akademik PDF makalelerini Türkçe Markdown ve PDF'e çeviren masaüstü penceresi."""

    def __init__(self) -> None:
        super().__init__()

        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("blue")

        self.title("Akademik PDF Çevirici (Gemini AI)")
        self.geometry("920x780")
        self.minsize(780, 680)

        self._config: AppConfig = load_config()
        self._cached_chunks: list[Chunk] = []
        self._cached_markdown: str = ""
        self._cached_pdf_path: Path | None = None
        self._cancel_event: threading.Event | None = None
        self._worker_thread: threading.Thread | None = None
        self._is_running: bool = False
        self._api_key_visible: bool = False

        self._build_ui()
        self._apply_loaded_config()

    def _build_ui(self) -> None:
        """Responsive arayüz bileşenlerini oluşturur."""
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(5, weight=1)

        # 1. Dosya ve Klasör Seçimi
        file_frame = ctk.CTkFrame(self)
        file_frame.grid(row=0, column=0, padx=16, pady=(14, 8), sticky="ew")
        file_frame.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(file_frame, text="Kaynak PDF:", width=120, anchor="w").grid(
            row=0, column=0, padx=(12, 8), pady=(12, 6), sticky="w"
        )
        self.pdf_path_var = ctk.StringVar()
        self.pdf_entry = ctk.CTkEntry(
            file_frame,
            textvariable=self.pdf_path_var,
            placeholder_text="İngilizce akademik PDF dosyasını seçin...",
        )
        self.pdf_entry.grid(row=0, column=1, padx=4, pady=(12, 6), sticky="ew")
        self.pdf_btn = ctk.CTkButton(
            file_frame, text="PDF Seç", width=110, command=self._on_select_pdf
        )
        self.pdf_btn.grid(row=0, column=2, padx=(6, 12), pady=(12, 6))

        # Dry-run analiz bilgisi
        self.dry_run_label = ctk.CTkLabel(
            file_frame,
            text="Henüz PDF seçilmedi.",
            text_color="#94a3b8",
            anchor="w",
        )
        self.dry_run_label.grid(row=1, column=1, columnspan=2, padx=4, pady=(0, 6), sticky="ew")

        ctk.CTkLabel(file_frame, text="Çıktı Klasörü:", width=120, anchor="w").grid(
            row=2, column=0, padx=(12, 8), pady=(4, 12), sticky="w"
        )
        self.output_dir_var = ctk.StringVar()
        self.output_entry = ctk.CTkEntry(
            file_frame,
            textvariable=self.output_dir_var,
            placeholder_text="Çevrilmiş _TR.md ve _TR.pdf dosyalarının kaydedileceği klasör...",
        )
        self.output_entry.grid(row=2, column=1, padx=4, pady=(4, 12), sticky="ew")
        self.output_btn = ctk.CTkButton(
            file_frame, text="Klasör Seç", width=110, command=self._on_select_output_dir
        )
        self.output_btn.grid(row=2, column=2, padx=(6, 12), pady=(4, 12))

        # 2. API Ayarları
        api_frame = ctk.CTkFrame(self)
        api_frame.grid(row=1, column=0, padx=16, pady=6, sticky="ew")
        api_frame.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(api_frame, text="Gemini API Key:", width=120, anchor="w").grid(
            row=0, column=0, padx=(12, 8), pady=(12, 6), sticky="w"
        )
        self.api_key_var = ctk.StringVar()
        self.api_key_entry = ctk.CTkEntry(
            api_frame,
            textvariable=self.api_key_var,
            show="*",
            placeholder_text="Gemini API anahtarınızı girin...",
        )
        self.api_key_entry.grid(row=0, column=1, padx=4, pady=(12, 6), sticky="ew")

        self.toggle_key_btn = ctk.CTkButton(
            api_frame,
            text="Göster",
            width=80,
            fg_color="#334155",
            hover_color="#475569",
            command=self._on_toggle_api_key,
        )
        self.toggle_key_btn.grid(row=0, column=2, padx=4, pady=(12, 6))

        self.save_config_btn = ctk.CTkButton(
            api_frame,
            text="Kaydet",
            width=90,
            command=self._on_save_config,
        )
        self.save_config_btn.grid(row=0, column=3, padx=(4, 12), pady=(12, 6))

        # Model & Bekleme Süresi
        model_row = ctk.CTkFrame(api_frame, fg_color="transparent")
        model_row.grid(row=1, column=0, columnspan=4, padx=12, pady=(4, 12), sticky="ew")
        model_row.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(model_row, text="Model:", width=120, anchor="w").grid(
            row=0, column=0, padx=(0, 8), sticky="w"
        )
        self.model_var = ctk.StringVar(value=DEFAULT_MODEL)
        self.model_combo = ctk.CTkComboBox(
            model_row,
            values=AVAILABLE_MODELS,
            variable=self.model_var,
        )
        self.model_combo.grid(row=0, column=1, padx=(0, 16), sticky="ew")

        ctk.CTkLabel(model_row, text="Bekleme Süresi (sn):", anchor="w").grid(
            row=0, column=2, padx=(0, 8), sticky="w"
        )
        self.delay_var = ctk.StringVar(value=str(DEFAULT_DELAY_SECONDS))
        self.delay_entry = ctk.CTkEntry(model_row, textvariable=self.delay_var, width=75)
        self.delay_entry.grid(row=0, column=3, sticky="w")
        self.delay_entry.bind("<KeyRelease>", lambda _e: self._refresh_estimate_label())
        self.delay_entry.bind("<FocusOut>", lambda _e: self._refresh_estimate_label())

        # 3. Terim Koruma ve Özel Sözlük
        terms_frame = ctk.CTkFrame(self)
        terms_frame.grid(row=2, column=0, padx=16, pady=6, sticky="ew")
        terms_frame.grid_columnconfigure(0, weight=1)

        self.preserve_terms_var = ctk.BooleanVar(value=True)
        self.preserve_terms_chk = ctk.CTkCheckBox(
            terms_frame,
            text="Psikoloji terimlerinin İngilizce orijinalini ilk geçişte parantez içinde koru (örn: öz-yeterlik (self-efficacy))",
            variable=self.preserve_terms_var,
        )
        self.preserve_terms_chk.grid(row=0, column=0, padx=12, pady=(10, 4), sticky="w")

        self.bilingual_var = ctk.BooleanVar(value=False)
        self.bilingual_chk = ctk.CTkCheckBox(
            terms_frame,
            text="İki Dilli (Bilingual) PDF çıktısı da oluştur (üstte küçük gri İngilizce orijinal, altta Türkçe çeviri)",
            variable=self.bilingual_var,
        )
        self.bilingual_chk.grid(row=1, column=0, padx=12, pady=(2, 6), sticky="w")

        ctk.CTkLabel(
            terms_frame,
            text="Psikoloji Terimleri / Özel Sözlük Notları (opsiyonel):",
            anchor="w",
        ).grid(row=2, column=0, padx=12, pady=(2, 4), sticky="w")

        self.glossary_textbox = ctk.CTkTextbox(terms_frame, height=68)
        self.glossary_textbox.grid(row=3, column=0, padx=12, pady=(0, 10), sticky="ew")

        # 4. Kontrol Butonları
        ctrl_frame = ctk.CTkFrame(self, fg_color="transparent")
        ctrl_frame.grid(row=3, column=0, padx=16, pady=6, sticky="ew")
        ctrl_frame.grid_columnconfigure(0, weight=1)
        ctrl_frame.grid_columnconfigure(1, weight=1)

        self.start_btn = ctk.CTkButton(
            ctrl_frame,
            text="Çeviriyi Başlat",
            height=40,
            font=ctk.CTkFont(size=14, weight="bold"),
            command=self._on_start_translation,
        )
        self.start_btn.grid(row=0, column=0, padx=(0, 6), sticky="ew")

        self.cancel_btn = ctk.CTkButton(
            ctrl_frame,
            text="Duraklat / İptal Et",
            height=40,
            fg_color="#991b1b",
            hover_color="#b91c1c",
            state="disabled",
            font=ctk.CTkFont(size=14, weight="bold"),
            command=self._on_cancel_translation,
        )
        self.cancel_btn.grid(row=0, column=1, padx=(6, 0), sticky="ew")

        # 5. İlerleme Çubuğu
        progress_frame = ctk.CTkFrame(self)
        progress_frame.grid(row=4, column=0, padx=16, pady=6, sticky="ew")
        progress_frame.grid_columnconfigure(0, weight=1)

        self.progress_label = ctk.CTkLabel(progress_frame, text="Bekleniyor...", anchor="w")
        self.progress_label.grid(row=0, column=0, padx=12, pady=(8, 4), sticky="ew")

        self.progress_bar = ctk.CTkProgressBar(progress_frame)
        self.progress_bar.grid(row=1, column=0, padx=12, pady=(0, 10), sticky="ew")
        self.progress_bar.set(0.0)

        # 6. Canlı Log Konsolu
        log_frame = ctk.CTkFrame(self)
        log_frame.grid(row=5, column=0, padx=16, pady=(6, 14), sticky="nsew")
        log_frame.grid_columnconfigure(0, weight=1)
        log_frame.grid_rowconfigure(1, weight=1)

        ctk.CTkLabel(log_frame, text="İşlem Günlüğü:", anchor="w").grid(
            row=0, column=0, padx=12, pady=(8, 4), sticky="w"
        )
        self.log_textbox = ctk.CTkTextbox(log_frame, state="disabled", wrap="word")
        self.log_textbox.grid(row=1, column=0, padx=12, pady=(0, 12), sticky="nsew")

    def _apply_loaded_config(self) -> None:
        """Açılışta config.json değerlerini arayüz alanlarına yükler."""
        if self._config.api_key:
            self.api_key_var.set(self._config.api_key)
        self.model_var.set(self._config.model or DEFAULT_MODEL)
        self.delay_var.set(str(self._config.delay_seconds))
        self.preserve_terms_var.set(self._config.preserve_english_terms)
        self.bilingual_var.set(self._config.bilingual_mode)
        if self._config.custom_glossary:
            self.glossary_textbox.insert("1.0", self._config.custom_glossary)
        if self._config.last_output_dir:
            self.output_dir_var.set(self._config.last_output_dir)

    def _append_log(self, message: str) -> None:
        """Salt okunur log konsoluna zaman damgalı satır ekler (thread-safe)."""
        def _write() -> None:
            timestamp = datetime.now().strftime("%H:%M:%S")
            self.log_textbox.configure(state="normal")
            self.log_textbox.insert("end", f"[{timestamp}] {message}\n")
            self.log_textbox.see("end")
            self.log_textbox.configure(state="disabled")

        self.after(0, _write)

    def _set_progress(self, completed: int, total: int, status_text: str) -> None:
        """İlerleme çubuğunu ve etiketini thread-safe günceller."""
        def _update() -> None:
            ratio = (completed / total) if total > 0 else 0.0
            percent = int(round(ratio * 100))
            self.progress_bar.set(ratio)
            self.progress_label.configure(text=f"{status_text} (%{percent})")

        self.after(0, _update)

    def _get_delay_seconds(self) -> int:
        """Arayüzdeki bekleme süresini güvenli tamsayıya dönüştürür."""
        raw = self.delay_var.get().strip()
        try:
            return max(0, int(raw))
        except ValueError:
            return DEFAULT_DELAY_SECONDS

    def _refresh_estimate_label(self) -> None:
        """Dry-run parça sayısına ve güncel bekleme süresine göre tahmini süreyi günceller."""
        if not self._cached_chunks:
            return
        total = len(self._cached_chunks)
        delay = self._get_delay_seconds()
        est_seconds = max(0, total - 1) * delay + total * 4
        est_minutes = max(1, math.ceil(est_seconds / 60))
        self.dry_run_label.configure(
            text=f"Hazır: {total} parça bulundu — Tahmini süre: ~{est_minutes} dk",
            text_color="#38bdf8",
        )

    def _on_toggle_api_key(self) -> None:
        """API anahtarı maskelemesini açar/kapatır."""
        self._api_key_visible = not self._api_key_visible
        self.api_key_entry.configure(show="" if self._api_key_visible else "*")
        self.toggle_key_btn.configure(text="Gizle" if self._api_key_visible else "Göster")

    def _collect_current_config(self) -> AppConfig:
        """Arayüzdeki güncel ayarlardan AppConfig nesnesi üretir."""
        return AppConfig(
            api_key=self.api_key_var.get().strip(),
            model=self.model_var.get().strip() or DEFAULT_MODEL,
            delay_seconds=self._get_delay_seconds(),
            preserve_english_terms=bool(self.preserve_terms_var.get()),
            bilingual_mode=bool(self.bilingual_var.get()),
            custom_glossary=self.glossary_textbox.get("1.0", "end").strip(),
            last_output_dir=self.output_dir_var.get().strip(),
        )

    def _on_save_config(self) -> None:
        """Ayarları config.json dosyasına kaydeder."""
        cfg = self._collect_current_config()
        saved_path = save_config(cfg)
        self._config = cfg
        self._append_log(f"Ayarlar kaydedildi: {saved_path}")

    def _on_select_pdf(self) -> None:
        """PDF dosyası seçtirir ve arka planda dry-run parçalama analizini başlatır."""
        selected = filedialog.askopenfilename(
            title="Akademik PDF Dosyası Seç",
            filetypes=[("PDF Dosyaları", "*.pdf"), ("Tüm Dosyalar", "*.*")],
        )
        if not selected:
            return

        pdf_path = Path(selected)
        self.pdf_path_var.set(str(pdf_path))
        if not self.output_dir_var.get().strip():
            self.output_dir_var.set(str(pdf_path.parent))

        self.dry_run_label.configure(
            text="PDF analiz ediliyor, parçalar hesaplanıyor...",
            text_color="#fbbf24",
        )
        self._append_log(f"PDF seçildi, ön analiz başlatılıyor: {pdf_path.name}")

        def _dry_run() -> None:
            try:
                extraction = extract_pdf_to_markdown(pdf_path)
                chunks = chunk_markdown(extraction.markdown_text)

                def _apply_result() -> None:
                    self._cached_pdf_path = pdf_path
                    self._cached_markdown = extraction.markdown_text
                    self._cached_chunks = chunks
                    self._refresh_estimate_label()
                    self._append_log(
                        f"Analiz tamamlandı: {extraction.page_count} sayfa, {len(chunks)} parça."
                    )
                    out_dir_str = self.output_dir_var.get().strip()
                    if out_dir_str:
                        ckpt = get_checkpoint_path(out_dir_str, pdf_path.stem)
                        if ckpt.exists():
                            self._append_log(
                                f"Not: Bu PDF için yarım kalmış checkpoint bulundu ({ckpt.name}). "
                                "Başlatıldığında kaldığı yerden devam edilecek."
                            )

                self.after(0, _apply_result)
            except Exception as exc:  # noqa: BLE001
                self.after(
                    0,
                    lambda: self.dry_run_label.configure(
                        text=f"Analiz hatası: {exc}",
                        text_color="#f87171",
                    ),
                )
                self._append_log(f"PDF analiz hatası: {exc}")

        threading.Thread(target=_dry_run, daemon=True).start()

    def _on_select_output_dir(self) -> None:
        """Çıktı klasörünü seçtirir."""
        selected = filedialog.askdirectory(title="Çıktı Klasörü Seç")
        if selected:
            self.output_dir_var.set(selected)

    def _set_running_state(self, running: bool) -> None:
        """Çalışma durumuna göre butonları aktif/pasif yapar."""
        def _update() -> None:
            self._is_running = running
            self.start_btn.configure(state="disabled" if running else "normal")
            self.pdf_btn.configure(state="disabled" if running else "normal")
            self.output_btn.configure(state="disabled" if running else "normal")
            self.cancel_btn.configure(state="normal" if running else "disabled")

        self.after(0, _update)

    def _on_cancel_translation(self) -> None:
        """Devam eden çeviri iş parçacığına duraklatma/iptal sinyali gönderir."""
        if self._cancel_event is not None and not self._cancel_event.is_set():
            self._cancel_event.set()
            self._append_log("Duraklatma/iptal isteği gönderildi. Mevcut adım sonlandırılıyor...")
            self.cancel_btn.configure(state="disabled")

    def _on_start_translation(self) -> None:
        """Doğrulamaları yapıp çeviri ve PDF üretim sürecini arka plan thread'inde başlatır."""
        if self._is_running:
            return

        pdf_raw = self.pdf_path_var.get().strip()
        out_raw = self.output_dir_var.get().strip()
        cfg = self._collect_current_config()

        if not pdf_raw:
            messagebox.showwarning("Eksik Bilgi", "Lütfen önce bir PDF dosyası seçin.")
            return
        pdf_path = Path(pdf_raw).expanduser()
        if not pdf_path.exists() or not pdf_path.is_file():
            messagebox.showerror("Hata", f"Seçilen PDF dosyası bulunamadı:\n{pdf_path}")
            return

        if not out_raw:
            messagebox.showwarning("Eksik Bilgi", "Lütfen çıktı klasörü seçin.")
            return
        output_dir = Path(out_raw).expanduser()

        api_key = cfg.resolved_api_key()
        if not api_key:
            messagebox.showwarning(
                "API Anahtarı Gerekli",
                "Lütfen Gemini API anahtarınızı girin (veya .env / config.json içine ekleyin).",
            )
            return

        save_config(cfg)
        self._config = cfg
        self._cancel_event = threading.Event()
        self._set_running_state(True)
        self._set_progress(0, 1, "Hazırlanıyor...")

        def _worker() -> None:
            try:
                # 1. PDF -> Sayfa etiketli EN Markdown çıkarımı
                if self._cached_pdf_path == pdf_path and self._cached_chunks:
                    chunks = self._cached_chunks
                    self._append_log(f"Önbellekten {len(chunks)} parça kullanılıyor.")
                else:
                    self._append_log(f"PDF metne dönüştürülüyor: {pdf_path.name}")
                    extraction = extract_pdf_to_markdown(
                        pdf_path=pdf_path,
                        output_dir=output_dir,
                        save_intermediate=True,
                    )
                    chunks = chunk_markdown(extraction.markdown_text)
                    self._cached_pdf_path = pdf_path
                    self._cached_markdown = extraction.markdown_text
                    self._cached_chunks = chunks
                    self._append_log(
                        f"Çıkarım tamamlandı: {extraction.page_count} sayfa, {len(chunks)} parça."
                    )

                # Ara EN.md dosyasını da çıktı klasörüne kaydet
                en_md_path = output_dir / f"{pdf_path.stem}_EN.md"
                output_dir.mkdir(parents=True, exist_ok=True)
                if self._cached_markdown and not en_md_path.exists():
                    en_md_path.write_text(self._cached_markdown, encoding="utf-8")
                    self._append_log(f"Sayfa etiketli kaynak Markdown kaydedildi: {en_md_path}")

                # 2. Gemini API ile çeviri
                result = translate_chunks(
                    chunks=chunks,
                    api_key=api_key,
                    model=cfg.model,
                    output_dir=output_dir,
                    pdf_stem=pdf_path.stem,
                    delay_seconds=cfg.delay_seconds,
                    preserve_english_terms=cfg.preserve_english_terms,
                    custom_glossary=cfg.custom_glossary,
                    bilingual=cfg.bilingual_mode,
                    cancel_event=self._cancel_event,
                    log_callback=self._append_log,
                    progress_callback=self._set_progress,
                )

                # 3. Türkçe MD + Akademik PDF (+ opsiyonel Bilingual PDF) çıktısı
                self._set_progress(result.total_chunks, result.total_chunks, "PDF oluşturuluyor...")
                export_res = export_translation(
                    translated_markdown=result.translated_markdown,
                    output_dir=output_dir,
                    base_name=pdf_path.stem,
                    log_callback=self._append_log,
                    bilingual_markdown=result.bilingual_markdown or None,
                )

                self._set_progress(result.total_chunks, result.total_chunks, "Tamamlandı!")
                bilingual_line = (
                    f"\n  - Bilingual: {export_res.bilingual_pdf_path}"
                    if export_res.bilingual_pdf_path
                    else ""
                )
                self._append_log(
                    f"BAŞARILI! Motor: {export_res.engine_used}\n"
                    f"  - Markdown: {export_res.md_path}\n"
                    f"  - PDF:      {export_res.pdf_path}{bilingual_line}"
                )
                dialog_bilingual = (
                    f"\nBilingual PDF: {export_res.bilingual_pdf_path}"
                    if export_res.bilingual_pdf_path
                    else ""
                )
                self.after(
                    0,
                    lambda msg=(
                        f"Dosyalar başarıyla oluşturuldu:\n\n"
                        f"MD: {export_res.md_path}\nPDF: {export_res.pdf_path}{dialog_bilingual}"
                    ): messagebox.showinfo("Çeviri Tamamlandı", msg),
                )
            except TranslationCancelledError as exc:
                self._append_log(f"İŞLEM DURAKLATILDI: {exc} (Checkpoint korundu.)")
                self.after(0, lambda: self.progress_label.configure(text="Duraklatıldı (Checkpoint korundu)"))
            except Exception as exc:  # noqa: BLE001
                self._append_log(f"HATA: {exc}")
                self.after(0, lambda: self.progress_label.configure(text="Hata oluştu"))
                self.after(0, lambda err=str(exc): messagebox.showerror("Çeviri Hatası", err))
            finally:
                self._set_running_state(False)

        self._worker_thread = threading.Thread(target=_worker, daemon=True)
        self._worker_thread.start()


def main() -> None:
    """Masaüstü uygulamasını başlatır."""
    app = AcademicTranslatorApp()
    app.mainloop()


if __name__ == "__main__":
    main()
