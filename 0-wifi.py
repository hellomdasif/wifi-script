#!/usr/bin/env python3
import argparse
import subprocess
import time
import re
import sys

ADB = "adb"
MACRO_TRIGGER_URL = "https://trigger.macrodroid.com/56c6e0f6-3cb1-4129-b2ef-cd6e10c24579/wifi"


def run(cmd, check=True, capture=True):
    if isinstance(cmd, str):
        shell = True
    else:
        shell = False
    p = subprocess.run(
        cmd,
        shell=shell,
        check=False,
        text=True,
        stdout=subprocess.PIPE if capture else None,
        stderr=subprocess.PIPE if capture else None,
    )
    if check and p.returncode != 0:
        raise RuntimeError(
            f"Command failed ({p.returncode}): {cmd}\nSTDOUT:{p.stdout}\nSTDERR:{p.stderr}"
        )
    return (p.stdout or "").strip()


def adb_shell(cmd, check=True):
    return run([ADB, "shell", cmd], check=check)


def phone_disable_wifi():
    adb_shell("svc wifi disable", check=False)


def phone_disable_hotspot_best_effort():
    for cmd in (
        "cmd wifi softap stop",
        "cmd connectivity tether stop wifi",
        "cmd connectivity tether stop",
    ):
        adb_shell(cmd, check=False)
        time.sleep(0.5)


def phone_enable_hotspot_best_effort(ssid=None, password=None):
    if ssid and password:
        adb_shell(
            f'cmd wifi softap set --ssid "{ssid}" --passphrase "{password}"',
            check=False,
        )
    attempts = [
        "cmd wifi softap start",
        "cmd connectivity tether start wifi",
    ]
    for cmd in attempts:
        adb_shell(cmd, check=False)
        time.sleep(1)
    out = adb_shell("dumpsys wifi | grep -i softap | head -n 5 || true", check=False)
    return "started" in out.lower() or "softap" in out.lower()


def ensure_hotspot_on(ssid, password, retries=3):
    for attempt in range(retries):
        phone_disable_wifi()
        if phone_enable_hotspot_best_effort(ssid, password):
            return True
        print(f"    ⚠️ Hotspot start attempt {attempt + 1} failed; retrying…")
        time.sleep(2)
    return False


def require_adb_device():
    out = run([ADB, "devices"], check=True)
    lines = [l.strip() for l in out.splitlines() if l.strip()]
    devs = [l for l in lines[1:] if "\tdevice" in l]
    if not devs:
        raise RuntimeError("No adb device found. Connect phone via USB and enable USB debugging.")
    if len(devs) > 1:
        raise RuntimeError("More than one adb device detected. Unplug others or set ADB serial.")
    return devs[0].split("\t")[0]


def phone_set_airplane(on: bool):
    state = "on" if on else "off"
    adb_shell(f"settings put global airplane_mode_on {'1' if on else '0'}", check=False)
    adb_shell(
        f"am broadcast -a android.intent.action.AIRPLANE_MODE --ez state {'true' if on else 'false'}",
        check=False,
    )
    print(f"    [OK] Requested airplane {state}")


def phone_wait_for_airplane_state(on: bool, timeout=10):
    target = "1" if on else "0"
    start = time.time()
    while time.time() - start < timeout:
        state = adb_shell("settings get global airplane_mode_on", check=False).strip()
        if state == target:
            return True
        time.sleep(0.5)
    return False


def mac_find_wifi_device():
    out = run(["networksetup", "-listallhardwareports"], check=True)
    blocks = out.split("\n\n")
    for block in blocks:
        if "Hardware Port: Wi-Fi" in block or "Hardware Port: AirPort" in block:
            m = re.search(r"Device:\s*(\S+)", block)
            if m:
                return m.group(1)
    return "en0"


def mac_join_wifi(device, ssid, password=None):
    run(["networksetup", "-setairportpower", device, "on"], check=False)
    cmd = ["networksetup", "-setairportnetwork", device, ssid]
    if password:
        cmd.append(password)
    run(cmd, check=True)


def mac_wait_for_connection(device, ssid, password=None, interval=3):
    attempt = 0
    while True:
        attempt += 1
        try:
            mac_join_wifi(device, ssid, password)
            print(f"    [OK] Joined Wi-Fi '{ssid}' on {device} (attempt {attempt})")
            return
        except Exception as exc:
            print(f"    ⚠️ Join attempt {attempt} failed: {exc} (retrying in {interval}s)")
            time.sleep(interval)


def mac_public_ip():
    try:
        return run(["curl", "-s", "--max-time", "3", "https://api.ipify.org"], check=True)
    except Exception:
        return None


def log_mac_ip(stage, retries=5, delay=2):
    ip = None
    for _ in range(retries):
        ip = mac_public_ip()
        if ip:
            break
        time.sleep(delay)
    print(f"Mac public IP {stage}: {ip or 'not determined'}")


def trigger_macro(url):
    print("    -> Triggering MacroDroid automation to flip Wi-Fi on the phone...")
    run(["curl", "-fsS", url], check=False)


def parse_args():
    parser = argparse.ArgumentParser(
        description="ADB script: toggle airplane, then enable hotspot and connect Mac to it."
    )
    parser.add_argument("--ssid", default="lol", help="Hotspot SSID to configure/join.")
    parser.add_argument(
        "--password",
        help="Hotspot password (WPA2). Leave blank for open networks.",
        default=None,
    )
    parser.add_argument(
        "--airplane-wait",
        type=int,
        default=5,
        help="Seconds to wait with airplane mode ON.",
    )
    parser.add_argument(
        "--post-hotspot-wait",
        type=int,
        default=5,
        help="Seconds to wait after starting hotspot before joining.",
    )
    return parser.parse_args()


def main():
    args = parse_args()
    if args.password == "":
        args.password = None
    print(f"Using hotspot SSID: '{args.ssid}'")
    if args.password:
        print("Using provided hotspot password.")
    else:
        print("No hotspot password set (open network).")

    log_mac_ip("before process")

    print("=== Airplane toggle -> hotspot on -> connect Mac to hotspot (best-effort) ===")

    serial = None
    try:
        serial = require_adb_device()
        print(f"[OK] ADB device: {serial}")
    except RuntimeError as exc:
        print(f"    ⚠️ {exc}")

    if serial:
        print("[1] Turn airplane mode ON, wait, then OFF")
        phone_disable_hotspot_best_effort()
        start = time.time()
        phone_set_airplane(True)
        if not phone_wait_for_airplane_state(True, timeout=args.airplane_wait):
            print("    ⚠️ Airplane mode did not report ON within the timeout.")
        elapsed = time.time() - start
        if elapsed < args.airplane_wait:
            time.sleep(args.airplane_wait - elapsed)
        phone_set_airplane(False)
        if not phone_wait_for_airplane_state(False, timeout=args.airplane_wait):
            print("    ⚠️ Airplane mode did not report OFF within the timeout.")
        time.sleep(3)

        print("[2] Enable hotspot on phone (best-effort)")
        hotspot_ok = ensure_hotspot_on(args.ssid, args.password)
        time.sleep(args.post_hotspot_wait)
        if hotspot_ok:
            print("    [OK] Hotspot commands sent; SoftAP appears to be running.")
        else:
            print("    ⚠️ Could not confirm hotspot state via dumpsys; OEM may block ADB hotspot control.")
    else:
        print("    ⚠️ Skipping airplane/hotspot steps because no adb device was detected.")

    print("[2.1] Trigger MacroDroid and wait before connecting")
    trigger_macro(MACRO_TRIGGER_URL)
    time.sleep(7)

    print("[3] Connect Mac to hotspot Wi-Fi")
    wifi_dev = mac_find_wifi_device()
    if not wifi_dev:
        print("    ❌ Could not find Wi-Fi device on Mac (networksetup).")
        sys.exit(3)

    mac_wait_for_connection(wifi_dev, args.ssid, args.password)

    log_mac_ip("after process")

    print("\nDone. Verify connectivity manually (open a webpage or ping).")


if __name__ == "__main__":
    main()
