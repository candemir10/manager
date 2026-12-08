# Akademik PDF Çeviri Masaüstü Uygulaması ve Yerel MCP Sunucusu

Çok sayfalı, tablolar ve istatistiksel veriler içeren (özellikle psikoloji alanındaki) İngilizce akademik PDF makalelerini işlemek için geliştirilmiş **iki bileşenli, platformlar arası** Python sistemi:

1. **Masaüstü Uygulaması (`src/gui/app.py`):** PDF'leri sayfa etiketlerini (`<!-- SAYFA N -->`) koruyarak Markdown'a dönüştürür, tabloları bölmeden akıllı parçalara ayırır, resmi `google-genai` SDK ile (rate-limit, exponential backoff ve checkpoint destekli) Türkçeye çevirir ve seçilen klasöre hem `<ad>_TR.md` hem de `<ad>_TR.pdf` olarak kaydeder.
2. **Yerel MCP Sunucusu (`src/mcp_server/server.py`):** `FastMCP` (`stdio`) üzerinden yapay zeka ajanlarına sayfa bazlı okuma (`sayfa_oku`), APA tablolarını yüksek çözünürlüklü PNG olarak kırpma (`tablo_kirp`, `sayfa_bolgesi_kirp`), künye/kaynakça çözümleme (`kunye_ve_kaynakca_oku`) ve taşma korumalı 16:9 PowerPoint sunumu üretme (`pptx_olustur`) araçlarını sunar.

---

## Yapılandırma (`config.json` / `.env`)

1. Proje kök dizinindeki `config.example.json` dosyasını `config.json` adıyla kopyalayın veya masaüstü uygulamasındaki **"Kaydet"** butonunu kullanın.
2. İsteğe bağlı olarak `.env` dosyası içine `GEMINI_API_KEY=...` ekleyebilirsiniz (`config.json` ve `.env` dosyaları `.gitignore` ile hariç tutulmuştur).

---

## 1. Ubuntu Kurulum ve Test Adımları

```bash
sudo apt update && sudo apt install -y python3-tk
uv sync
uv run python -m src.gui.app
```

> **Not:** PDF çıktısı için sistemde `chromium`, `chromium-browser` veya `google-chrome` kuruluysa headless olarak kullanılır; hiçbiri yoksa `weasyprint` (`uv pip install weasyprint`) fallback olarak denenir.
>
> **macOS (`Darwin`) Desteği:** Sistemde `/Applications/Google Chrome.app/Contents/MacOS/Google Chrome` mevcutsa otomatik olarak headless PDF üretimi için kullanılır; bulunamazsa `weasyprint` fallback devreye girer.

---

## 2. Windows `.exe` Derleme Komutu (`CustomTkinter` ve `pymupdf` varlıkları dahil)

```bash
uv run pyinstaller --noconfirm --onefile --windowed --name "AkademikPDFCevirici" --collect-all customtkinter --collect-all pymupdf --collect-all pymupdf4llm src/gui/app.py
```

Derleme tamamlandığında çalıştırılabilir dosya `dist/AkademikPDFCevirici.exe` konumunda oluşturulur. `config.json` dosyasını `.exe` ile aynı klasöre koyabilirsiniz.

---

## 3. Antigravity / MCP İstemcisi Bağlantı Rehberi

1. Proje kök dizinindeki `mcp_config.example.json` dosyasını açın:
   ```json
   {
     "mcpServers": {
       "academic-pdf-mcp": {
         "command": "uv",
         "args": [
           "--directory",
           "/MUTLAK/PROJE/YOLU/article-manager",
           "run",
           "python",
           "-m",
           "src.mcp_server.server"
         ]
       }
     }
   }
   ```
2. `/MUTLAK/PROJE/YOLU/article-manager` değerini bu projenin bilgisayarınızdaki **tam (mutlak) klasör yoluyla** değiştirin (örneğin `/Users/kullanici/Desktop/article-manager` veya `C:\\Users\\kullanici\\Desktop\\article-manager`).
3. Bu yapılandırmayı Antigravity veya kullandığınız MCP istemcisinin `mcp_config.json` / sunucu ayarlarına ekleyin.

### Örnek Kullanım Komutu

MCP sunucusu bağlandıktan sonra ajanınıza şu şekilde bir görev verebilirsiniz:

> *"Şu PDF dosyasının 1, 3, 6 ve 9. sayfalarındaki bilgileri akademik bütünlüğü bozmadan PPTX sunumu haline getir, tabloları resim olarak ekle ve son slayta APA 7 kaynakçasını yaz"*

---

## Birim Testleri

```bash
uv run pytest
```
