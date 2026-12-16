# BOND // 007 Recon Robot (v4.2.0)

**ESP32-C3 SuperMini** tabanlı, Android telefonu **28BYJ-48** step motorlu kule üzerinde **12 × 30° = 360°** döndürebilen, **H.264 1080p/720p @ 30 FPS WebRTC FPV** canlı görüntü + ses + telsiz + **Depth Anything V2 3D/VR** oda haritalama özellikli keşif robotu.

> **Sıfır QR, sıfır tünel, sıfır ayar:** PC uygulamasını aç + Telefonda `Bond.apk`'yı aç → **2 saniyede otomatik P2P bağlanır** (Wi-Fi, Hotspot veya 4G/5G).

---

## Arkadaşının PC'sinde Sıfırdan Çalıştırma (2 Dakika)

### 1. Repoyu Klonla ve Python Ortamını Kur
```powershell
git clone <REPO_URL>
cd bond
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### 2. Masaüstü Uygulamasını Başlat
Doğrudan çalıştırmak için:
```powershell
.\.venv\Scripts\python.exe run_bond.py
```
Veya masaüstüne tek tık **`Bond.exe`** paketi oluşturmak için:
```powershell
powershell -ExecutionPolicy Bypass -File .\build_bond.ps1
```

### 3. Telefona Uygulamayı Kur (`apk/Bond.apk`)
- Repodaki hazır **`apk/Bond.apk`** (v4.2.0) dosyasını Android telefona atıp kur (Android Studio/Gradle gerektirmez).
- İlk açılışta **Kamera, Mikrofon ve Bluetooth** izinlerini 1 kez onayla.

### 4. ESP32-C3 Mini (İsteğe Bağlı Yeniden Yükleme)
- Hazır derlenmiş binary: `firmware_bin/bond_robot.bin` (v2.0.0 BLE + kablosuz OTA).
- Kaynak koddan derlemek için PlatformIO (`firmware/platformio.ini`, ortam: `robot_c3`):
  ```powershell
  pio run -d firmware -e robot_c3 -t upload
  ```

---

## Kontroller
| Tuş | Görev |
|---|---|
| `W A S D` | 2× N20 motorları sür |
| `Q / E` | Kuleyi sola / sağa 30° döndür |
| `T` | 360° tam tur fotoğraf (12×30°) + otomatik 3D/VR |
| `R` | Tek fotoğraf çek |
| `F` | Telefon flaşını aç / kapat |
| `X` | Dışarıyı duy / duyma (varsayılan kapalı) |
| `Z` | Basılı tut ve konuş (telsiz) |
| `SPACE` | Acil durdur (STOP) |

---

## Proje Yapısı
- `bond/` — Python masaüstü sunucusu (`server.py`), 360° panorama (`panorama.py`), Depth Anything V2 3D/VR (`depth3d.py`, `.glb`/`.ply` export) ve PyWebView arayüzü (`ui/index.html`, `ui/phone.html`, `ui/vr.html`).
- `android/` — Native Kotlin Android uygulaması (`BleRobotBridge`, `BondForegroundService`, `WebViewAssetLoader` ile gömülü HTTPS arayüz).
- `apk/Bond.apk` — Doğrudan telefona kurulabilir son sürüm APK (v4.2.0).
- `firmware/` — ESP32-C3 Mini PlatformIO projesi (`NimBLE` + dual-slot kablosuz BLE OTA + DRV8833 motor/step kontrol).
- `firmware_bin/bond_robot.bin` — Hazır derlenmiş ESP32-C3 v2.0.0 firmware.
- `models/depth_anything_v2_small.onnx` — Depth Anything V2 3D/VR derinlik modeli.
- `docs/` — Proje raporu, devre şeması PDF'i, A3 sergi posteri ve bağlantı rehberi.
- `tests/` — Arka uç testleri (`pytest -v`).
