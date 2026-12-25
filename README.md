# BOND // 007 Recon Robot (v4.2.0)

**ESP32-C3 SuperMini** tabanlı; üzerindeki Android telefonu **28BYJ-48** step motorlu kule ile **12 × 30° = 360°** döndürebilen, **donanımsal H.264 1080p/720p @ 30 FPS WebRTC FPV** canlı görüntü, **3.8× ortam dinleme**, **0-ping telsiz (`Z`)**, **kablosuz BLE OTA güncelleme** ve **Depth Anything V2 3D/VR (`.glb` / `.ply` / WebXR)** oda haritalama sunan tam otonom keşif robotu projesi.

> **Sıfır QR, sıfır tünel, sıfır ağ ayarı:** PC uygulamasını aç + Telefonda `Bond.apk`'yı aç → **2 saniyede otomatik P2P bağlanır** (aynı Wi-Fi, Hotspot veya farklı 4G/5G ağlarında çalışır).

## Architecture / Stack

```text
Hardware / Firmware (ESP32-C3 + DRV8833 + 28BYJ-48)
        ▲  BLE GATT (NimBLE) & BLE OTA
        ▼
Camera & Bridge (ESP32-CAM / Android Kotlin WebRTC)
        ▲  P2P WebRTC stream / control
        ▼
PC Scripts & 3D Pipeline (Python + Depth Anything V2 ONNX ──► Unity / WebXR)
        ▲
        ▼
Control UI (Edge WebView2 / Web HTML-CSS-JS)
```

- **Hardware & Firmware (`firmware/`):** C++ / PlatformIO (`ESP32-C3 SuperMini`, 2× DRV8833 motor sürücü, 28BYJ-48 360° kule, dual-slot BLE OTA).
- **PC Scripts & 3D/VR (`bond/`, `run_bond.py`, `models/`):** Python masaüstü kontrolcü, P2P WebRTC sinyal/kontrol, `Depth Anything V2` (`.onnx`) derinlik haritalama ve `.glb` / `.ply` çıktıları (Unity / WebXR uyumlu).
- **UI & Mobile Bridge (`bond/ui/`, `android/`):** Edge WebView2 / tarayıcı kontrol arayüzü (HTML/CSS/JS) ve Native Kotlin Android istemcisi.

---

## 1. Sistem Mimarisi (Tek Bakışta)

```text
[ PC (Bond.exe / Python + Edge WebView2) ]
        ▲
        │ 1) ntfy.sh (HTTPS Port 443) üzerinden 2 sinyalde otomatik buluşma
        │ 2) Direkt P2P WebRTC:
        │    - Video: H.264 1080p/720p @ 30 FPS (0-jitter buffer)
        │    - Ses:   3.8× güçlendirilmiş oda mikrofonu + Opus Z-telsiz + P2P ses çalma
        │    - bond-rt   (unordered, 0-retransmit): WASD / Q / E / S / ping
        │    - bond-ctrl (reliable): Fotoğraf paketleri, ses dosyaları, telemetri
        ▼
[ Android Telefon (apk/Bond.apk v4.2.0 — Native Kotlin + WebViewAssetLoader) ]
        ▲
        │ 2 cm Bluetooth Low Energy (BLE GATT — NimBLE, MTU 247, 7.5–15 ms)
        ▼
[ Robot (ESP32-C3 SuperMini v2.0.0 — Dual-Slot Kablosuz BLE OTA) ]
        ├── DRV8833 #1 ──► 2× N20 Sürüş Motoru (20 kHz PWM, 650 ms dead-man watchdog)
        └── DRV8833 #2 ──► 28BYJ-48 Step Motor (Bipolar mod, 2048 adım/tur, 12×30° kule)
```

---

## 2. Sıfırdan Kurulum ve Kullanım Kılavuzu

### A. Bilgisayar Kurulumu (Windows 10/11)
1. **Repoyu klonla ve Python sanal ortamını kur (Python 3.10+):**
   ```powershell
   git clone https://github.com/ehekim/project-bond.git
   cd project-bond
   python -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   ```
2. **Uygulamayı doğrudan çalıştır:**
   ```powershell
   .\.venv\Scripts\python.exe run_bond.py
   ```
   *(İsteğe bağlı: Tarayıcıda açmak için `.\.venv\Scripts\python.exe run_bond.py --browser`)*
3. **Masaüstüne tek tık bağımsız `Bond.exe` paketi oluşturmak için (opsiyonel):**
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\build_bond.ps1
   ```
   Bu komut `C:\Bond` ve `Masaüstü\Bond` klasörlerine tüm bağımlılıklardan arındırılmış `Bond.exe` + `Bond.apk` + `models` + `firmware` paketini kurar ve masaüstüne `BOND` kısayolu ekler.

### B. Telefon Kurulumu (Android)
1. Repodaki hazır **`apk/Bond.apk`** (v4.2.0) dosyasını Android telefona kopyalayıp kur (Android Studio/Gradle kurmana gerek yoktur).
2. İlk açılışta **Kamera, Mikrofon, Konum ve Bluetooth (Yakındaki Cihazlar)** izinlerini **1 kez** onayla.
3. Telefonu robotun üzerindeki yatay (landscape) yuvaya yerleştir.

### C. Her Kullanımda Başlatma (2 Adım)
1. Bilgisayarda **BOND** uygulamasını aç.
2. Telefonda **BOND** uygulamasını aç → sağ üstte **`PC BAĞLI`** ve **`ROBOT ✓`** yeşile döner.
   - Ekranda altta tek bir **`EKRANI KARART`** tuşu vardır (OLED siyah gizli mod; çıkmak için çift dokun).
   - *İpucu:* En düşük ping (5–20 ms) için PC ve telefonun aynı Wi-Fi veya telefon Hotspot'unda olması önerilir.

---

## 3. Kontroller ve Özellikler

| Tuş / Buton | Görev |
|---|---|
| **`W A S D`** | 2× N20 sürüş motorlarını sürer (hız kaydırıcısı: 80–255 PWM) |
| **`Q` / `E`** | Kuleyi sola / sağa **30°** döndürür |
| **`T`** | **360° Tam Tur Fotoğraf** (12 × 30° otomatik çeker, `panorama_360.jpg` birleştirir ve otomatik **Depth Anything V2 3D/VR** sahnesi üretir) |
| **`R`** | Anlık tek HD fotoğraf çeker |
| **`F`** | Telefon arka flaşını açar / kapatır |
| **`X`** | Dışarıyı duy / duyma (ilk açılışta **kapalı** başlar; açıldığında 3.8× dinamik kompresörlü ses verir) |
| **`Z`** | Basılı tut ve konuş (0-ping WebRTC Opus telsiz) |
| **`SPACE`** / **`STOP`** | Acil durdur (tüm motorları keser ve devam eden 360° turu iptal eder) |
| **`GECE GÖRÜŞ`** | Normal → Yeşil NVG → Siyah-Beyaz yüksek kontrast CRT modu |
| **`1×` / Tekerlek** | 1× – 3× dijital zoom |
| **`↻ 0°`** | Kamera açısını 90° adımlarla döndürür (tercihi kaydeder) |
| **`REC`** | Canlı görüntü + 3.8× oda sesini `.webm` görev videosu olarak `videos/` klasörüne kaydeder |
| **`SES ÇAL`** | Telefon hoparlöründen Bip / Radar / Siren veya bilgisayardan yüklenen `.mp3`/`.wav` dosyalarını P2P çalar |
| **`3D / VR`** | Çekilen kareleri veya 360° panoramayı **Depth Anything V2** (`models/depth_anything_v2_small.onnx`) ile derinlik haritasına çevirir, **`.glb` + `.ply`** üretir ve `/vr` WebXR 3D görüntüleyicide açar |

---

## 4. Donanım ve Devre Bağlantı Tablosu

Detaylı görsel şema için: [`docs/BOND_Devre_Semasi.pdf`](docs/BOND_Devre_Semasi.pdf)

### Güç Hattı
- **18650 Li-Ion Pil** → **TP4056 (Type-C)** şarj/koruma → **MT3608 (Type-C)** step-up (**`5.0V`** çıkış)
- **ESP32-C3 SuperMini:** `5V` pinine MT3608 `OUT+`, `GND` pinine ortak `GND`.
- **2× Kırmızı DRV8833 Sürücü:**
  - `VM` ← MT3608 `OUT+ (5.0V)`
  - `GND` ← Ortak `GND`
  - **`STBY` ← ESP32 `3V3` (Zorunlu! Boşta kalırsa motorlar dönmez.)**

### ESP32-C3 SuperMini Pinout (`firmware/src/robot/config.h`)
| Bileşen | DRV8833 Pini | ESP32-C3 GPIO | Açıklama |
|---|---|---|---|
| **Sol N20 Motor** | DRV #1 `AIN1` / `AIN2` | `GPIO 0` / `GPIO 1` | Çıkış: `AO1` / `AO2` |
| **Sağ N20 Motor** | DRV #1 `BIN1` / `BIN2` | `GPIO 3` / `GPIO 4` | Çıkış: `BO1` / `BO2` |
| **28BYJ-48 Step** | DRV #2 `AIN1` / `AIN2` | `GPIO 5` / `GPIO 6` | Bobin A (Pembe / Turuncu) |
| **28BYJ-48 Step** | DRV #2 `BIN1` / `BIN2` | `GPIO 7` / `GPIO 10` | Bobin B (Sarı / Mavi) — *Bipolar mod (kırmızı orta uç boş)* |
| **Durum LED'i** | Dahili Mavi LED | `GPIO 8` (Active-Low) | Çift yanıp sönme = BLE bağlı, yavaş = bekliyor, sabit = hareket |

---

## 5. Geliştirici Devralma Rehberi (Bayrağı Devam Ettirmek İçin)

### A. Otomatik Bağlantı Odasını Değiştirme (`ROOM_ID`)
İki farklı robot veya arkadaş grubu çakışmasın istersen, şu iki dosyada aynı `ROOM_ID` değerini değiştirmen yeterlidir:
- Masaüstü: `bond/ui/index.html` (`const ROOM_ID = "bond007-efe-9421";`)
- Telefon: `bond/ui/phone.html` ve `android/app/src/main/assets/phone.html` (`const ROOM_ID = "bond007-efe-9421";`)

### B. BLE GATT Protokolü (ESP32-C3 ↔ Android)
- **Cihaz Adı:** `BOND-ROBOT`
- **Service UUID:** `b0070000-1962-4007-b007-000000000001`
- **RX (Write / Write-NR):** `b0070001-1962-4007-b007-000000000001`
  - `D <sol> <sağ>` (`-255..+255` sürüş + 650 ms watchdog besleme)
  - `S` (Acil durdur), `N <derece>` (Step kule döndür, ör. `N 30`, `N -30`)
  - `T` (12×30° 360° tur başlat), `A` (Turu iptal et), `P` (Telemetri iste)
  - `O START <byte>` / `O END` / `O ABORT` (Kablosuz BLE OTA)
- **TX (Notify):** `b0070002-...` → JSON telemetri (`{"v":"2.0.0","a":0,"t":0,"i":0,"n":12,"l":0,"r":0,"m":0,"b":0,"w":0}`)
- **OTA (Write / Write-NR):** `b0070003-...` → 200 byte'lık ikili firmware blokları

### C. ESP32-C3 Firmware Derleme & Yükleme
- Hazır ikili dosya: `firmware_bin/bond_robot.bin` (`v2.0.0`, `min_spiffs.csv` dual-slot OTA).
- PlatformIO ile derleyip USB üzerinden yüklemek için:
  ```powershell
  pio run -d firmware -e robot_c3 -t upload
  ```

### D. Android APK Derleme (`android/`)
`bond/ui/phone.html` üzerinde değişiklik yaptıktan sonra mutlaka `android/app/src/main/assets/phone.html` dosyasına kopyalayıp Gradle ile release APK alın:
```powershell
Copy-Item bond\ui\phone.html android\app\src\main\assets\phone.html -Force
cd android
gradle assembleRelease --no-daemon
Copy-Item app\build\outputs\apk\release\app-release.apk ..\apk\Bond.apk -Force
```
*(Gerekli araçlar: JDK 17 + Android SDK 34 + Gradle 8.7)*

### E. Otomatik Testler
```powershell
.\.venv\Scripts\pytest.exe -v
```
Tüm backend rotaları, WASD mikseri, seri köprü simülasyonu, 360° panorama birleştirme ve Depth Anything V2 `.glb`/`.ply` çıktıları test edilir.

---

## 6. Proje Dosya Yapısı

- `bond/` — Python backend (`server.py`, `depth3d.py`, `panorama.py`, `controller.py`, `protocol.py`, `ui/`)
- `android/` — Native Kotlin Android uygulaması (`MainActivity.kt`, `BleRobotBridge.kt`, `BondForegroundService.kt`, `BondUpdater.kt`)
- `apk/Bond.apk` — Doğrudan telefona kurulabilir son sürüm APK (`v4.2.0`)
- `firmware/` — PlatformIO ESP32-C3 gömülü yazılımı (`src/robot/`)
- `firmware_bin/bond_robot.bin` — Hazır ESP32-C3 firmware (`v2.0.0`)
- `models/depth_anything_v2_small.onnx` — Depth Anything V2 ONNX derinlik modeli (94.5 MB)
- `docs/` — Proje raporu (`BOND_Proje_Raporu.pdf`), devre şeması (`BOND_Devre_Semasi.pdf`), A3 sergi posteri (`BOND_Proje_Posteri.pdf`), sunum paketi ve sohbet arşivi
- `tests/test_bond_backend.py` — Pytest arka uç test paketi
- `build_bond.ps1` & `Bond.spec` — Tek tık bağımsız `Bond.exe` derleme ve dağıtım scripti

---

## Lisans

Bu projenin kendi kaynak kodu [`LICENSE`](LICENSE) dosyası kapsamında **PolyForm Noncommercial License 1.0.0** (`PolyForm-Noncommercial-1.0.0`) ile lisanslanmıştır. Kişisel kullanım, okul/eğitim projeleri, araştırma ve ticari olmayan geliştirme/dağıtım serbesttir; **ticari kullanım yasaktır** (ayrı yazılı izin gerekir).

```text
Required Notice: Copyright (c) 2026 ehekim (https://github.com/ehekim/project-bond)
```

> **Üçüncü taraf bileşenler:** `Depth Anything V2 Small ONNX` modeli ve Python/Android/ESP32 bağımlılıkları kendi lisanslarına tabidir.
