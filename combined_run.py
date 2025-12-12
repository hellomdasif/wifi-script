#!/usr/bin/env python3
"""Standalone script that runs the adb-based hotspot prep plus the token wheel."""

import argparse
import asyncio
import base64
import json
import os
import random
import secrets
import string
import subprocess
import sys
import time
import re
from pathlib import Path

import aiohttp
import blackboxprotobuf
from psycopg2 import sql
from db_config import get_pg_params, get_pg_connection

ADB = "adb"
MACRO_TRIGGER_URL = "https://trigger.macrodroid.com/56c6e0f6-3cb1-4129-b2ef-cd6e10c24579/wifi"

# ------------------------------
# configuration overrides
# ------------------------------
CONCURRENCY = 500
OFFSET = 8000
BATCH_SIZE = 500
BATCH_DELAY = 0
RUN_COUNT = 1
TOTAL_TO_PROCESS = 20000


# --------------------------------------
# adb/hotspot helpers (from 0-wifi.py)
# --------------------------------------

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
    return None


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


def wait_for_connectivity(timeout, interval):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            ip = run(["curl", "-s", "--max-time", "3", "https://api.ipify.org"], check=True)
        except Exception:
            ip = None
        if ip:
            print(f"[2] Connectivity verified (public IP {ip}).")
            return True
        print("[2] Waiting for internet connectivity…")
        time.sleep(interval)
    print("[!] Timeout reached while waiting for connectivity.")
    return False


def run_wifi_workflow(args):
    print("Using hotspot SSID: '{ssid}'".format(ssid=args.ssid))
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


# ============================================================
#   1-Enter copy logic (from the existing file)
# ============================================================

WS_TIMEOUT = 0
PRINT_SUMMARY = True
RETRY_LIMIT = 3
BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config" / "config.json"
TOKEN_FILE = "tokens.json"
ROOM_PATH = "room"
WS_URL = "wss://i-875.olaparty.com/ikxd_cproxy"
EXTRACTION_TOKEN = (
    "sMhY24CLjb7eJ3CbdbWwQMjFEs5jkkKq4xCCUeu1%2B%2BrAWmW%2F%2FAPPQGZw16lV3VFB%2C"
    "nNM9ovMxw6%2FbcA1TmstmZv8SX7pl0YljKP%2Bt%2F3sEE6AdjUEuB1zRjybWxKJFBuyHW9Y"
    "SvBvu7wvKNs6Io9J29FHNgcHg5%2BCsl6%2F%2BqlPDpu275Sq5pd1saHVS7raPehNGg%2Bj"
    "AbXhPD%2B0fzRUm6hqBVIgPLMA7kGStv9eD3rch3UCuLYzY8JSHEZwmQdImOX9iIJmBTQEtI"
    "1bAsFoqbKptuVsmKNk5Htc0GU7FNYXpSaJJz7HcHYHafnCIOBXtg1VqUy8SF%2Bz7mIQQOT"
    "swkJ1OvOC2zrZ2paosvDmOdpxAzVk4Fb23V%2ByEPZBapmpulVxVz5vc5nq2qOF%2BIx28Pw"
    "13%2F0Eo4J48M436IVRYfUbt27%2B%2FYgoRH6eGHNF2lTRXYzYIw0fT4hOvG%2F6KQqiAQYL"
    "tZoazBM6kpzM%2FB3Im4wFeyQUhhB%2FL%2B529XjYnQnoTZKcZ"
)
LANGS = ["en_in", "hi_in", "en_us", "en_np"]
ANDROID_VERS = ["8.1", "9", "10", "11", "12"]
CPU_ARCHES = ["arm_32", "arm_64", "armv7", "arm64-v8a"]
SDK_VERS = ["23", "24", "25", "26", "28", "30"]
DEVICES = [
    "Samsung SM-G988N", "OnePlus A6010", "Xiaomi Mi 10",
    "Pixel 6", "Pixel 7", "Vivo V23", "Realme X3"
]


def random_websocket_key():
    return base64.b64encode(os.urandom(16)).decode()


def random_device_id():
    return secrets.token_hex(16)


def extract_headers(token):
    return {
        "X-DeviceId": random_device_id(),
        "X-OsType": "android",
        "X-App-Channel": "official",
        "X-Auth-Token": token,
        "X-DeviceType": random.choice(DEVICES),
        "X-App-Ver": "32400",
        "X-Lang": random.choice(LANGS),
        "X-Os-Ver": random.choice(ANDROID_VERS),
        "X-CpuArch": random.choice(CPU_ARCHES),
        "X-Client-Net": "1",
        "X-Sdk-Ver": random.choice(SDK_VERS),
        "Upgrade": "websocket",
        "Connection": "Upgrade",
        "Sec-WebSocket-Key": random_websocket_key(),
        "Sec-WebSocket-Version": "13",
        "User-Agent": "com.live.party/716"
    }


def extract_c_code(raw: bytes):
    txt = ''.join(chr(b) if 32 <= b <= 126 else ' ' for b in raw)
    m = re.search(r"C_[A-Za-z0-9_]+", txt)
    return m.group(0) if m else None


async def extract_channel_code():
    if not os.path.exists(ROOM_PATH):
        print("[X] Missing room file")
        return None

    payload = open(ROOM_PATH, "rb").read()

    async with aiohttp.ClientSession() as session:
        async with session.ws_connect(
            f"{WS_URL}?token={EXTRACTION_TOKEN}",
            headers=extract_headers(EXTRACTION_TOKEN),
            timeout=20
        ) as ws:

            await ws.send_bytes(payload)
            await ws.receive()
            msg = await ws.receive()

            if msg.type != aiohttp.WSMsgType.BINARY:
                return None

            return extract_c_code(msg.data)


def rand_str(n=12):
    return ''.join(random.choices(string.ascii_letters + string.digits, k=n))


def rand_int(max_value=2_000_000_000):
    return random.randint(1, max_value)


def rand_android_version():
    return random.choice(["10", "11", "12", "13", "14"])


def rand_model():
    return random.choice([
        "SM-G998B", "SM-A528B", "SM-M336B", "SM-F946B",
        "SM-S918N", "Pixel 6", "Pixel 7", "Pixel 8 Pro"
    ])


def rand_cpu_arch():
    return random.choice(["armv7", "arm64", "aarch64", "armeabi-v7a"])


def safe_load_json(path):
    try:
        return json.load(open(path, "r", encoding="utf-8"))
    except UnicodeDecodeError:
        return json.load(open(path, "r", encoding="latin-1"))


def load_config():
    if not CONFIG_PATH.exists():
        return {}
    try:
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def build_followers2(channel_code):
    msg = safe_load_json("11dec.json")
    typedef = safe_load_json("11def.json")

    msg["3"]["16"]["2"] = rand_str(20)
    msg["3"]["16"]["1"] = f"https://img.cdn/{rand_str(10)}.jpg"
    msg["3"]["2"] = rand_int()
    msg["3"]["31"]["2"] = str(rand_int(10**18))
    msg["3"]["37"]["1"]["5"] = rand_int(4000000)
    msg["3"]["37"]["1"]["4"] = rand_int(4000000)
    msg["3"]["37"]["1"]["1"] = rand_str(8)
    msg["3"]["37"]["4"] = rand_str(8)
    msg["3"]["37"]["3"] = rand_model()
    msg["3"]["37"]["2"] = rand_int(9999)
    msg["3"]["14"]["3"] = rand_cpu_arch()
    msg["3"]["14"]["2"] = rand_android_version()
    msg["3"]["14"]["1"] = rand_model()
    msg["3"]["14"]["5"] = rand_int(9999)
    msg["1"]["12"]["2"] = str(rand_int())
    msg["1"]["4"]["12"] = rand_int()
    msg["1"]["2"] = rand_int()
    msg["3"]["1"] = channel_code
    msg["1"]["6"] = channel_code

    return blackboxprotobuf.encode_message(msg, typedef)


def load_tokens():
    try:
        cfg = get_pg_params()
        lease_exp_col = cfg.get("lease_expires_at_column", cfg.get("lease_column", "lease_expires_at"))
        token_col = cfg.get("token_column", "token")
        schema = cfg.get("schema", "public")
        table = cfg["table"]
        with get_pg_connection(cfg) as conn, conn.cursor() as cur:
            try:
                count_sql = sql.SQL(
                    """
                    SELECT COUNT(*) FROM {table}
                    WHERE {lease_col} IS NULL
                       OR {lease_col} = ''
                       OR LOWER({lease_col}::text) = 'null'
                    """
                ).format(
                    table=sql.Identifier(schema, table),
                    lease_col=sql.Identifier(lease_exp_col),
                )
                cur.execute(count_sql)
                unleased_count = cur.fetchone()[0]
                print(f"[i] Unleased rows in DB: {unleased_count}")
            except Exception as exc2:
                print(f"[!] Failed counting unleased rows: {exc2}")

            query = sql.SQL(
                """
                SELECT {field}
                FROM {table}
                WHERE {lease_col} IS NULL
                   OR {lease_col} = ''
                   OR LOWER({lease_col}::text) = 'null'
                """
            ).format(
                field=sql.Identifier(token_col),
                table=sql.Identifier(schema, table),
                lease_col=sql.Identifier(lease_exp_col),
            )
            cur.execute(query)
            rows = cur.fetchall()
            tokens = [r[0] for r in rows if r and r[0]]
            if tokens:
                print(f"[i] Loaded {len(tokens)} tokens from DB ({cfg.get('table')} table).")
                return tokens
    except Exception as exc:
        print(f"[!] DB token load skipped due to error: {exc}")

    cfg = load_config()
    scrape_cfg = cfg.get("scrape", {})

    if isinstance(scrape_cfg.get("tokens"), list) and scrape_cfg["tokens"]:
        print(f"[i] Loaded {len(scrape_cfg['tokens'])} tokens from config.scrape.tokens")
        return scrape_cfg["tokens"]

    token_file = scrape_cfg.get("token_file", TOKEN_FILE)
    token_path = Path(token_file)
    if not token_path.is_absolute():
        token_path = BASE_DIR / token_path

    if token_path.exists():
        try:
            tokens = json.load(open(token_path, "r"))
            print(f"[i] Loaded {len(tokens)} tokens from file: {token_path}")
            return tokens
        except Exception as exc:
            print(f"[!] Failed to load tokens from {token_path}: {exc}")
            return []
    print("[!] No tokens found (DB/config/file).")
    return []

AUTH_TOKENS = load_tokens()
TOTAL_TOKENS_AVAILABLE = len(AUTH_TOKENS)
TOKENS = AUTH_TOKENS[OFFSET:]

success_count = 0
error_count = 0

async def send_ws_payload(session, token, channel_code):
    global success_count, error_count

    for attempt in range(1, RETRY_LIMIT + 1):
        try:
            payload = build_followers2(channel_code)

            async with session.ws_connect(
                f"{WS_URL}?token={token}",
                headers=extract_headers(token),
                timeout=WS_TIMEOUT
            ) as ws:
                await ws.send_bytes(payload)

            success_count += 1
            return "ws_sent"

        except Exception as e:
            if attempt == RETRY_LIMIT:
                error_count += 1
                return f"err:{getattr(e, 'status', '') or getattr(e, 'args', [e])[0]}"
            await asyncio.sleep(0.1)

async def process_token(sema, session, token, idx, total, channel_code):
    async with sema:

        if PRINT_SUMMARY:
            print(f"[{idx}/{total}] → sending")

        result = await send_ws_payload(session, token, channel_code)

        if PRINT_SUMMARY:
            print(f"[{idx}/{total}] → {result}")

        return result

async def send_batch_tokens(channel_code, batch_tokens, processed_before, total_target):
    global success_count, error_count

    sema = asyncio.Semaphore(CONCURRENCY)
    connector = aiohttp.TCPConnector(limit=0)
    timeout = aiohttp.ClientTimeout(total=None)

    async with aiohttp.ClientSession(connector=connector, timeout=timeout) as session:
        tasks = [
            process_token(
                sema,
                session,
                batch_tokens[i],
                processed_before + i + 1,
                total_target,
                channel_code,
            )
            for i in range(len(batch_tokens))
        ]
        await asyncio.gather(*tasks)


def run_batches(channel_code, args):
    if not TOKENS:
        print("[!] No tokens available after applying OFFSET/TOTAL_TO_PROCESS.")
        return

    total_target = TOTAL_TO_PROCESS if TOTAL_TO_PROCESS else len(TOKENS)
    if total_target == 0:
        print("[!] No tokens left to process.")
        return

    batch_goal = (total_target + BATCH_SIZE - 1) // BATCH_SIZE

    for run_idx in range(1, RUN_COUNT + 1):
        global success_count, error_count
        success_count = 0
        error_count = 0
        processed = 0
        start_time = time.time()

        if RUN_COUNT > 1:
            print(f"\n[2] Run {run_idx}/{RUN_COUNT}: {total_target} tokens in {batch_goal} batches.")
        else:
            print(f"\n[2] Run {run_idx}/{RUN_COUNT}: {total_target} tokens total ({batch_goal} batches).")

        batch_number = 0
        while processed < total_target:
            batch_number += 1
            print(f"\n--- Batch {batch_number}/{batch_goal} ---")
            run_wifi_workflow(args)
            if not wait_for_connectivity(args.connectivity_timeout, args.connectivity_interval):
                print("[!] Connectivity never came up; aborting.")
                sys.exit(2)

            remaining = total_target - processed
            batch_tokens = []
            if remaining > 0:
                batch_size = min(BATCH_SIZE, remaining)
                token_count = len(TOKENS)
                for i in range(batch_size):
                    batch_tokens.append(TOKENS[(processed + i) % token_count])
            if not batch_tokens:
                break

            asyncio.run(send_batch_tokens(channel_code, batch_tokens, processed, total_target))
            processed += len(batch_tokens)

            if BATCH_DELAY:
                print(f"✔ Waiting {BATCH_DELAY}s before next batch...")
                time.sleep(BATCH_DELAY)

        end_time = time.time()
        print(f"\n======== SUMMARY (run {run_idx}/{RUN_COUNT} ) ========")
        print("Target tokens this run:", total_target)
        print("Total tokens available:", TOTAL_TOKENS_AVAILABLE)
        print("Success:", success_count)
        print("Errors:", error_count)
        print(f"Time taken: {end_time - start_time:.2f}s")
        print("====================================\n")


def parse_args():
    parser = argparse.ArgumentParser(
        description="Toggle the mobile hotspot, verify connectivity, then run the copy workflow."
    )
    parser.add_argument("--ssid", default="lol", help="Hotspot SSID to configure/join.")
    parser.add_argument("--password", help="Hotspot password (WPA2).")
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
    parser.add_argument(
        "--connectivity-timeout",
        type=int,
        default=90,
        help="Seconds to spend waiting for internet connectivity.",
    )
    parser.add_argument(
        "--connectivity-interval",
        type=int,
        default=5,
        help="Seconds between connectivity checks.",
    )
    return parser.parse_args()


def main():
    args = parse_args()

    print("[1] Extracting channel code...")
    channel = asyncio.run(extract_channel_code())
    if not channel:
        print("[X] Channel extraction failed")
        return

    print("✔ Channel =", channel)
    run_batches(channel, args)


if __name__ == "__main__":
    main()
