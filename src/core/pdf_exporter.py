"""Çevrilmiş Markdown metninden akademik CSS'li HTML5 ve PDF dışa aktarıcı."""

from __future__ import annotations

import html
import platform
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import markdown

LogCallback = Callable[[str], None]

ACADEMIC_CSS = """
@page {
    size: A4;
    margin: 20mm;
}

body {
    font-family: "Segoe UI", "DejaVu Sans", Arial, sans-serif;
    font-size: 10.5pt;
    line-height: 1.62;
    color: #1f2937;
    background-color: #ffffff;
    max-width: 100%;
    margin: 0;
    padding: 0;
}

h1, h2, h3, h4, h5, h6 {
    color: #0f172a;
    margin-top: 1.3em;
    margin-bottom: 0.45em;
    line-height: 1.3;
    page-break-after: avoid;
    break-after: avoid;
}

h1 {
    font-size: 16pt;
    border-bottom: 1.5px solid #cbd5e1;
    padding-bottom: 4pt;
}

h2 {
    font-size: 13.5pt;
    border-bottom: 1px solid #e2e8f0;
    padding-bottom: 2pt;
}

h3 {
    font-size: 11.5pt;
}

p {
    margin-top: 0;
    margin-bottom: 0.75em;
    text-align: justify;
    word-wrap: break-word;
    overflow-wrap: break-word;
}

ul, ol {
    margin-top: 0.3em;
    margin-bottom: 0.8em;
    padding-left: 1.6em;
}

li {
    margin-bottom: 0.25em;
}

table {
    width: 100%;
    border-collapse: collapse;
    margin: 1em 0;
    font-size: 9pt;
    table-layout: auto;
    page-break-inside: avoid;
    break-inside: avoid;
}

thead {
    display: table-header-group;
}

tr {
    page-break-inside: avoid;
    break-inside: avoid;
}

th, td {
    border: 1px solid #94a3b8;
    padding: 5pt 7pt;
    text-align: left;
    vertical-align: top;
    word-wrap: break-word;
    overflow-wrap: break-word;
}

th {
    background-color: #e2e8f0;
    color: #0f172a;
    font-weight: 700;
}

tbody tr:nth-child(even) {
    background-color: #f8fafc;
}

blockquote {
    border-left: 3px solid #64748b;
    margin: 0.8em 0;
    padding: 0.4em 0.9em;
    background-color: #f8fafc;
    color: #334155;
    page-break-inside: avoid;
    break-inside: avoid;
}

code, pre {
    font-family: "Consolas", "DejaVu Sans Mono", monospace;
    font-size: 9pt;
    background-color: #f1f5f9;
    border-radius: 3px;
}

code {
    padding: 1pt 3pt;
}

pre {
    padding: 8pt;
    white-space: pre-wrap;
    word-wrap: break-word;
    page-break-inside: avoid;
    break-inside: avoid;
}

.bilingual-pair {
    margin-bottom: 11pt;
    page-break-inside: avoid;
    break-inside: avoid;
}

.bilingual-en {
    font-size: 8.5pt;
    line-height: 1.42;
    color: #64748b;
    border-left: 2px solid #cbd5e1;
    padding-left: 8pt;
    margin-bottom: 4pt;
}

.bilingual-en h1,
.bilingual-en h2,
.bilingual-en h3,
.bilingual-en h4 {
    font-size: 9.5pt;
    color: #64748b;
    border-bottom: none;
    margin-top: 0.4em;
    margin-bottom: 0.2em;
}

.bilingual-en p {
    margin-bottom: 0.35em;
}

.bilingual-tr {
    font-size: 10.5pt;
    line-height: 1.6;
    color: #1f2937;
}

.bilingual-tr > :first-child {
    margin-top: 0;
}
"""

_BILINGUAL_PAIR_RE = re.compile(
    r"<!--\s*BILINGUAL_PAIR_START\s*-->\s*"
    r"<!--\s*BILINGUAL_EN\s*-->\s*(.*?)\s*"
    r"<!--\s*BILINGUAL_TR\s*-->\s*(.*?)\s*"
    r"<!--\s*BILINGUAL_PAIR_END\s*-->",
    re.DOTALL,
)


@dataclass(frozen=True)
class ExportResult:
    """Dışa aktarılan Markdown ve PDF dosyalarının yolları."""

    md_path: Path
    pdf_path: Path
    engine_used: str
    bilingual_pdf_path: Path | None = None


def _wrap_html5_document(html_body: str, title: str) -> str:
    """HTML gövdesini UTF-8 meta etiketi ve gömülü akademik CSS ile sarmalar."""
    escaped_title = html.escape(title)
    return (
        "<!DOCTYPE html>\n"
        '<html lang="tr">\n'
        "<head>\n"
        '  <meta charset="UTF-8">\n'
        '  <meta name="viewport" content="width=device-width, initial-scale=1.0">\n'
        f"  <title>{escaped_title}</title>\n"
        f"  <style>{ACADEMIC_CSS}</style>\n"
        "</head>\n"
        "<body>\n"
        f"{html_body}\n"
        "</body>\n"
        "</html>\n"
    )


def build_academic_html(markdown_text: str, title: str = "Akademik Çeviri") -> str:
    """Markdown içeriğini gömülü akademik CSS ile UTF-8 HTML5 belgesine dönüştürür."""
    html_body = markdown.markdown(
        markdown_text,
        extensions=["tables", "fenced_code", "nl2br"],
    )
    return _wrap_html5_document(html_body, title)


def build_bilingual_html(bilingual_markdown: str, title: str = "Akademik Çeviri (İki Dilli)") -> str:
    """Üstte küçük gri İngilizce orijinal, altta Türkçe çeviri gösteren HTML5 belgesi üretir."""
    extensions = ["tables", "fenced_code", "nl2br"]
    fragments: list[str] = []
    cursor = 0

    for match in _BILINGUAL_PAIR_RE.finditer(bilingual_markdown):
        before = bilingual_markdown[cursor : match.start()].strip()
        if before:
            fragments.append(markdown.markdown(before, extensions=extensions))

        en_md = match.group(1).strip()
        tr_md = match.group(2).strip()
        en_html = markdown.markdown(en_md, extensions=extensions)
        tr_html = markdown.markdown(tr_md, extensions=extensions)
        fragments.append(
            '<div class="bilingual-pair">\n'
            f'  <div class="bilingual-en">{en_html}</div>\n'
            f'  <div class="bilingual-tr">{tr_html}</div>\n'
            "</div>"
        )
        cursor = match.end()

    tail = bilingual_markdown[cursor:].strip()
    if tail:
        fragments.append(markdown.markdown(tail, extensions=extensions))

    return _wrap_html5_document("\n".join(fragments), title)


def _find_headless_browser() -> Path | None:
    """İşletim sistemine göre headless PDF baskı destekli tarayıcı ikilisini bulur."""
    system = platform.system()

    if system == "Windows":
        candidates = [
            Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
            Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
        ]
        for candidate in candidates:
            if candidate.exists():
                return candidate
        for cmd in ("msedge", "msedge.exe", "chrome", "chrome.exe"):
            found = shutil.which(cmd)
            if found:
                return Path(found)
        return None

    if system == "Darwin":
        mac_candidates = [
            Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
            Path("/Applications/Chromium.app/Contents/MacOS/Chromium"),
            Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"),
        ]
        for candidate in mac_candidates:
            if candidate.exists():
                return candidate
        for cmd in ("google-chrome", "chromium", "msedge"):
            found = shutil.which(cmd)
            if found:
                return Path(found)
        return None

    # Linux / Ubuntu
    for cmd in ("chromium", "chromium-browser", "google-chrome"):
        found = shutil.which(cmd)
        if found:
            return Path(found)
    return None


def _render_pdf_with_browser(browser_path: Path, html_path: Path, pdf_path: Path) -> None:
    """Headless Chromium/Edge/Chrome kullanarak HTML dosyasını PDF'e yazdırır."""
    cmd = [
        str(browser_path),
        "--headless",
        "--disable-gpu",
        "--no-pdf-header-footer",
        f"--print-to-pdf={pdf_path}",
        html_path.resolve().as_uri(),
    ]
    if platform.system() == "Linux":
        cmd.insert(3, "--no-sandbox")

    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    if proc.returncode != 0 or not pdf_path.exists() or pdf_path.stat().st_size == 0:
        err_detail = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(
            f"Headless tarayıcı PDF oluşturamadı (kod={proc.returncode}): {err_detail}"
        )


def _render_pdf_with_weasyprint(html_content: str, pdf_path: Path) -> None:
    """Tarayıcı yoksa WeasyPrint ile PDF üretir."""
    try:
        from weasyprint import HTML  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError(
            "PDF dönüştürmek için uygun bir tarayıcı (Windows: Edge, macOS: Google Chrome, "
            "Linux: chromium/chromium-browser/google-chrome) veya `weasyprint` paketi bulunamadı."
        ) from exc

    HTML(string=html_content).write_pdf(str(pdf_path))


def _html_to_pdf(
    html_content: str,
    pdf_path: Path,
    browser_path: Path | None,
    log_fn: LogCallback,
) -> str:
    """HTML içeriğini mevcut headless tarayıcı veya WeasyPrint ile PDF dosyasına yazar."""
    if browser_path is not None:
        log_fn(f"PDF dönüştürme motoru seçildi ({platform.system()}): {browser_path}")
        with tempfile.NamedTemporaryFile(
            mode="w",
            suffix=".html",
            encoding="utf-8",
            delete=False,
        ) as tmp:
            tmp.write(html_content)
            tmp_html_path = Path(tmp.name)

        try:
            _render_pdf_with_browser(browser_path, tmp_html_path, pdf_path)
            return f"headless-browser:{browser_path.name}"
        finally:
            try:
                tmp_html_path.unlink(missing_ok=True)
            except OSError as exc:
                log_fn(f"Uyarı: Geçici HTML silinemedi ({tmp_html_path}): {exc}")

    log_fn(
        f"{platform.system()} üzerinde headless tarayıcı bulunamadı; WeasyPrint fallback deneniyor..."
    )
    _render_pdf_with_weasyprint(html_content, pdf_path)
    return "weasyprint"


def export_translation(
    translated_markdown: str,
    output_dir: str | Path,
    base_name: str,
    log_callback: LogCallback | None = None,
    bilingual_markdown: str | None = None,
) -> ExportResult:
    """Çevrilmiş metni `<ad>_TR.md`, `<ad>_TR.pdf` ve istenirse `<ad>_BILINGUAL.pdf` olarak kaydeder."""
    def _log(msg: str) -> None:
        if log_callback is not None:
            log_callback(msg)

    target_dir = Path(output_dir).expanduser().resolve()
    target_dir.mkdir(parents=True, exist_ok=True)

    md_path = target_dir / f"{base_name}_TR.md"
    pdf_path = target_dir / f"{base_name}_TR.pdf"

    md_path.write_text(translated_markdown, encoding="utf-8")
    _log(f"Çevrilmiş Markdown kaydedildi: {md_path}")

    browser_path = _find_headless_browser()
    html_content = build_academic_html(translated_markdown, title=f"{base_name} (TR)")
    engine_used = _html_to_pdf(html_content, pdf_path, browser_path, _log)
    _log(f"Çevrilmiş PDF kaydedildi: {pdf_path}")

    bilingual_pdf_path: Path | None = None
    if bilingual_markdown and bilingual_markdown.strip():
        bilingual_pdf_path = target_dir / f"{base_name}_BILINGUAL.pdf"
        bilingual_html = build_bilingual_html(
            bilingual_markdown,
            title=f"{base_name} (Bilingual EN-TR)",
        )
        _html_to_pdf(bilingual_html, bilingual_pdf_path, browser_path, _log)
        _log(f"İki dilli (Bilingual) PDF kaydedildi: {bilingual_pdf_path}")

    return ExportResult(
        md_path=md_path,
        pdf_path=pdf_path,
        engine_used=engine_used,
        bilingual_pdf_path=bilingual_pdf_path,
    )
