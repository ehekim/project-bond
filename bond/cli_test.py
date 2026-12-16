"""Interactive terminal tester for BOND ESP-NOW link, WASD drive & 360° photo tour.

Usage:
    python -m bond.cli_test              # Auto-detect Big ESP32 COM port
    python -m bond.cli_test COM5         # Explicit COM port
"""
from __future__ import annotations

import sys
import time
from typing import Any

from bond.controller import BondController

try:
    import msvcrt
except ImportError:  # pragma: no cover
    msvcrt = None  # type: ignore[assignment]


def _print_help() -> None:
    print(
        "\n=== BOND ESP-NOW Terminal Test Araci ===\n"
        "  W / A / S / D  : Robotu sur (her basista kisa komut, SPACE durdurur)\n"
        "  E              : 12x30° 360° Fotograf Turunu Baslat\n"
        "  X              : Turu Iptal Et / Acil Durdur\n"
        "  P              : Tek Fotograf Cek (BLE Deklansor testi)\n"
        "  [ / ]          : Step motoru -30° / +30° cevir (kalibrasyon)\n"
        "  T              : ESP-NOW Ping & Sinyal Testi\n"
        "  I              : Kopru + Robot Durumunu Yazdir\n"
        "  SPACE          : Durdur (STOP)\n"
        "  Q              : Cikis\n"
    )


def main() -> int:
    port = sys.argv[1] if len(sys.argv) > 1 else None
    ports = BondController.list_ports()
    print("Bulunan COM portlari:")
    if not ports:
        print("  (Hicbir COM portu bulunamadi — Buyuk ESP32 USB ile takili mi?)")
        return 1
    for p in ports:
        tag = " [ESP32?]" if p["likely_esp32"] else ""
        print(f"  - {p['device']}: {p['description']}{tag}")

    ctrl = BondController()

    def on_event(msg: dict[str, Any]) -> None:
        ev = msg["event"]
        name = ev.get("event", "")
        if name == "paired":
            print(f"\n[ESP-NOW] Bond ile eslesti! Robot MAC: {ev.get('robot_mac')}")
        elif name == "tour_event":
            r = msg["state"]["robot"]
            print(
                f"\n[360° TUR] Durum: {r['tour_state_label']} | "
                f"Foto: {r['photo_index']}/{r['photo_total']} | "
                f"Aci: {r['angle_deg']}° | BLE: {'Bagli' if r['ble_connected'] else 'Yok'}"
            )
        elif name == "serial_disconnected":
            print(f"\n[HATA] Seri baglanti koptu: {ev.get('error')}")

    ctrl.subscribe(on_event)

    try:
        snap = ctrl.connect(port)
    except Exception as exc:
        print(f"Baglanti hatasi: {exc}")
        return 1

    print(f"\nKopru baglandi: {snap['bridge']['port']}")
    print("Bond ESP-NOW ping testi yapiliyor...")
    pong = ctrl.ping(timeout=2.0)
    if pong:
        print(
            f"[OK] ESP-NOW CALISIYOR! Gecikme: {pong.get('rtt_ms')} ms | "
            f"Sinyal (Kopru/Robot): {pong.get('bridge_rssi')} / {pong.get('robot_rssi')} dBm | "
            f"Telefon BLE: {'Bagli' if pong.get('ble') else 'Henuz eslesmedi'}"
        )
    else:
        print("[BEKLENIYOR] Bond'dan henuz yanit gelmedi (ESP32-C3 acik mi?). 'T' ile tekrar dene.")

    _print_help()

    try:
        if msvcrt is None:
            print("Windows konsolu disinda interaktif tus yakalama desteklenmiyor.")
            return 0

        while True:
            if msvcrt.kbhit():
                ch = msvcrt.getwch().lower()
                if ch == "q":
                    break
                elif ch == "w":
                    ctrl.set_wasd(w=True)
                    print("[SURUS] ILERI (W)")
                elif ch == "s":
                    ctrl.set_wasd(s=True)
                    print("[SURUS] GERI (S)")
                elif ch == "a":
                    ctrl.set_wasd(a=True)
                    print("[SURUS] SOL (A)")
                elif ch == "d":
                    ctrl.set_wasd(d=True)
                    print("[SURUS] SAG (D)")
                elif ch == " ":
                    ctrl.stop()
                    print("[DUR] STOP")
                elif ch == "e":
                    ctrl.start_photo_tour()
                    print("[E] 12x30° 360° Fotograf Turu baslatildi!")
                elif ch == "x":
                    ctrl.stop()
                    print("[X] Acil durdur / tur iptal!")
                elif ch == "p":
                    ctrl.take_single_photo()
                    print("[P] Tek fotograf komutu gonderildi.")
                elif ch == "[":
                    ctrl.nudge_stepper(-30)
                    print("[STEP] -30° ceviriliyor...")
                elif ch == "]":
                    ctrl.nudge_stepper(30)
                    print("[STEP] +30° ceviriliyor...")
                elif ch == "t":
                    res = ctrl.ping(timeout=1.5)
                    if res:
                        print(
                            f"[PONG] {res.get('rtt_ms')} ms | "
                            f"RSSI: {res.get('bridge_rssi')}/{res.get('robot_rssi')} dBm | "
                            f"BLE: {res.get('ble')}"
                        )
                    else:
                        print("[PING] Yanit yok (zaman asimi).")
                elif ch == "i":
                    ctrl.request_info()
                    ctrl.request_status()
                    time.sleep(0.15)
                    s = ctrl.get_snapshot()
                    print(f"[DURUM] Bridge={s['bridge']} | Robot={s['robot']}")
            time.sleep(0.02)
    except KeyboardInterrupt:
        pass
    finally:
        ctrl.disconnect()
        print("\nBond baglantisi kapatildi.")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
