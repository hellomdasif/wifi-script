#!/usr/bin/env python3
# ============================================================
#   GLOBAL SETTINGS
# ============================================================

import asyncio
import os
import json
import aiofiles
import aiohttp
import random
import secrets
import base64
import re
import blackboxprotobuf
import time
import string
from pathlib import Path
from psycopg2 import sql
from db_config import get_pg_params, get_pg_connection
# ===================== USER SETTINGS =========================

CONCURRENCY = 1000
WS_TIMEOUT = 0
PRINT_SUMMARY = True
RETRY_LIMIT = 3

OFFSET = 9000

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config" / "config.json"
TOKEN_FILE = "tokens.json"

USE_BATCHING = True
BATCH_SIZE = 1000
BATCH_DELAY = 0
RUN_COUNT = 1
TOTAL_TO_PROCESS = 1000  # set an int to limit how many tokens to process (None = all)

# ============================================================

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

# ============================================================
#   RANDOM HEADERS
# ============================================================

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

# ============================================================
#   CHANNEL EXTRACTOR
# ============================================================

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

# ============================================================
#   RANDOMIZATION HELPERS
# ============================================================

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

# ============================================================
#   PROTOBUF RANDOM BUILDER  (returns bytes)
# ============================================================

def build_followers2(channel_code):

    msg = safe_load_json("11dec.json")
    typedef = safe_load_json("11def.json")

    # Full randomization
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

    # Insert extracted channel code
    msg["3"]["1"] = channel_code
    msg["1"]["6"] = channel_code

    return blackboxprotobuf.encode_message(msg, typedef)

# ============================================================
#   TOKEN LOADING
# ============================================================

def load_tokens():
    # Try DB first
    try:
        cfg = get_pg_params()
        lease_exp_col = cfg.get("lease_expires_at_column", cfg.get("lease_column", "lease_expires_at"))
        token_col = cfg.get("token_column", "token")
        schema = cfg.get("schema", "public")
        table = cfg["table"]
        with get_pg_connection(cfg) as conn, conn.cursor() as cur:
            # Log how many unleased rows exist before fetching tokens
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
if TOTAL_TO_PROCESS is not None:
    TOKENS = AUTH_TOKENS[OFFSET:OFFSET + TOTAL_TO_PROCESS]
else:
    TOKENS = AUTH_TOKENS[OFFSET:]
TOKENS_PROCESSED = len(TOKENS)

# ============================================================
#   WEBSOCKET SEND WITH RANDOM PAYLOAD PER TOKEN
# ============================================================

success_count = 0
error_count = 0

async def send_ws_payload(session, token, channel_code):
    global success_count, error_count

    for attempt in range(1, RETRY_LIMIT + 1):
        try:
            # NEW RANDOMIZED PAYLOAD PER TOKEN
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

# ============================================================
#   MAIN EXECUTION
# ============================================================

async def run_all_tokens(channel_code):
    total = len(TOKENS)
    sema = asyncio.Semaphore(CONCURRENCY)

    connector = aiohttp.TCPConnector(limit=0)
    timeout = aiohttp.ClientTimeout(total=None)

    async with aiohttp.ClientSession(connector=connector, timeout=timeout) as session:

        if USE_BATCHING:
            for start in range(0, total, BATCH_SIZE):
                batch = TOKENS[start:start+BATCH_SIZE]
                print(f"▶ Batch {start//BATCH_SIZE+1} ({len(batch)} tokens)")

                tasks = [
                    process_token(
                        sema, session, batch[i],
                        OFFSET + start + i + 1, OFFSET + total,
                        channel_code
                    )
                    for i in range(len(batch))
                ]

                await asyncio.gather(*tasks)
                print(f"✔ Waiting {BATCH_DELAY}s...")
                await asyncio.sleep(BATCH_DELAY)

        else:
            tasks = [
                process_token(sema, session, TOKENS[i], i+1, total, channel_code)
                for i in range(total)
            ]
            await asyncio.gather(*tasks)

# ============================================================
#   MAIN
# ============================================================

async def main():
    global success_count, error_count

    print("[1] Extracting channel code...")
    channel = await extract_channel_code()
    if not channel:
        print("[X] Channel extraction failed")
        return

    print("✔ Channel =", channel)

    for run_idx in range(1, RUN_COUNT + 1):
        success_count = 0
        error_count = 0

        if RUN_COUNT > 1:
            print(f"\n[2] Run {run_idx}/{RUN_COUNT}: Sending WS payload with full randomization...")
        else:
            print("[2] Sending WS payload with full randomization...")

        start = time.time()
        await run_all_tokens(channel)
        end = time.time()

        print("\n======== SUMMARY (run {}/{} ) ========".format(run_idx, RUN_COUNT))
        print("Total tokens available:", TOTAL_TOKENS_AVAILABLE)
        print("Tokens processed this run:", TOKENS_PROCESSED)
        print("Success:", success_count)
        print("Errors:", error_count)
        print(f"Time taken: {end - start:.2f}s")
        print("=====================================\n")


if __name__ == "__main__":
    asyncio.run(main())
