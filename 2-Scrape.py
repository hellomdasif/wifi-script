#!/usr/bin/env python3
import argparse
import asyncio
import aiohttp
import base64
import os
import random
import time
import json
import gzip
import msgpack
import re
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
import copy

SCRIPT_ROOT = Path(__file__).resolve().parent
THIRD_PARTY_LIB = SCRIPT_ROOT / "third_party"
for extra_path in (THIRD_PARTY_LIB, SCRIPT_ROOT):
    if extra_path.exists():
        str_path = str(extra_path)
        if str_path not in sys.path:
            sys.path.insert(0, str_path)

import blackboxprotobuf

from db_config import get_pg_connection, get_pg_params
from psycopg2.extras import RealDictCursor

# ==================== CONSTANTS =====================
WS_URL = "wss://api.olaparty.com/ikxd_cproxy"
DEFAULT_AUTH_TOKEN = (
    "wy2R37rVwQOgpLRE73YMoP5VEgh27ABfEJeh6116XKxFIDPOmIaXggWmsbL1rkMh%2C"
    "nNM9ovMxw6%2BczWj8jFnABJXlQW%2BvlqXZRfhdfR9P9IWgznX1Pfl%2BTvScBYPJMuP"
    "oXGbZV958K6kozPcfjI06GKgsckIYlXLvLD1PO4VmeVzaHEG%2FT4rEjRrq10gOdoTH"
    "GKdQXSgyRE7Hzxd5dvhZ3mKVeg4VizUwcmmnpP91ZCUwDGAnY2778veXjXoslpqUn0"
    "yQdblShFnrxI51wOgQ8t4ul53tsraDxC0xN5TvCG6CVGXeRAqVD%2B%2F%2BVItEwHf"
    "%2FhuQYKqkv1ijUi8sb%2B%2BRMSJC%2B3ti3WwjZIz%2BPlsQIpbLa9xJ9V4rCKGi3"
    "%2BJ%2Bm86oAErvaONWYkMJShWfy70YLtJfy8m04QxMwWlqbmQgByHbGHkSFpRDLkW"
    "2jKe3cCDOFkcZM%2FL3HuZvCXCmPMearKTp4JDAjWzpSdi05elEDWV8Zl5sXP9hnHP"
    "emNAH4CvFeAuLdnOfpGHu944tOxZTNNA%3D%3D"
)
AUTH_TOKEN = os.environ.get("SCRAP_AUTH_TOKEN", DEFAULT_AUTH_TOKEN)

BASE_DIR = SCRIPT_ROOT
ROOM_PATH_DEFAULT = BASE_DIR / "room"
ROOM_PATH = ROOM_PATH_DEFAULT
EXTRACTION_TOKEN = os.environ.get("SCRAP_EXTRACTION_TOKEN", AUTH_TOKEN)
CLI_ARGS = None
CLI_CHANNEL_CODE = None

EXTRACTION_TARGETS = {
    "aryan": 4446774998,
}
DEFAULT_EXTRACTION_TARGET = "aryan"
EXTRACTION_TARGET = DEFAULT_EXTRACTION_TARGET
EXTRACTION_UID = EXTRACTION_TARGETS[DEFAULT_EXTRACTION_TARGET]

CLIENT_DB_PATH = Path("Client.db")
DB_PARAMS = get_pg_params()
ACCOUNTS_DB_PATH = None  # deprecated; kept for backward compatibility
ACCOUNTS_TABLE = DB_PARAMS.get("table", "users")
EXTRA_DB_PATH = BASE_DIR / "extra.sqlite"
STATUS_DONE = "DONE"
STATUS_PROCESSED = "Processed"
IST_TZ = timezone(timedelta(hours=5, minutes=30))



class Palette:
    GREEN = ""
    BLUE = ""
    YELLOW = ""
    CYAN = ""
    RED = ""
    RESET = ""


def emoji(msg: str, color: str = Palette.RESET, icon: str = "") -> str:
    prefix = f"{icon} " if icon else ""
    return f"{prefix}{msg}"


def log_success(msg: str):
    print(emoji(msg, Palette.GREEN, "✅"))


def log_info(msg: str):
    print(emoji(msg, Palette.CYAN, "ℹ️"))


def log_warn(msg: str):
    print(emoji(msg, Palette.YELLOW, "⚠️"))


def log_error(msg: str):
    print(emoji(msg, Palette.RED, "❌"))



PROTO_TEMPLATE_MSG_CONST = {
    "1": {
        "10": 0,
        "3": 0,
        "12": {
            "1": "X-Pcid",
            "2": "1152921504612180879",
        },
        "4": {"12": 1852399470},
        "7": "Channel.GetOnlines",
        "9": 1,
        "6": "C_1994468331872220672_V2_IN_0_IN",
        "2": 1764659044332,
        "1": "net.ihago.channel.srv.mgr",
        "8": "0.0.0",
    },
    "3": {
        "1": "C_1994468331872220672_V2_IN_0_IN",
        "4": 0,
        "3": 0,
        "2": {"3": 20, "2": 0, "1": 0, "4": 0},
    },
    "2": 0,
}

PROTO_TEMPLATE_TYPEDEF_CONST = {
    "1": {
        "type": "message",
        "message_typedef": {
            "10": {"type": "int", "name": ""},
            "3": {"type": "int", "name": ""},
            "12": {
                "type": "message",
                "message_typedef": {
                    "1": {"type": "bytes", "name": ""},
                    "2": {"type": "bytes", "name": ""},
                },
                "name": "",
            },
            "4": {
                "type": "message",
                "message_typedef": {"12": {"type": "fixed32", "name": ""}},
                "name": "",
            },
            "7": {"type": "bytes", "name": ""},
            "9": {"type": "int", "name": ""},
            "6": {"type": "bytes", "name": ""},
            "2": {"type": "int", "name": ""},
            "1": {"type": "bytes", "name": ""},
            "8": {"type": "bytes", "name": ""},
        },
        "name": "",
    },
    "3": {
        "type": "message",
        "message_typedef": {
            "1": {"type": "bytes", "name": ""},
            "4": {"type": "int", "name": ""},
            "3": {"type": "int", "name": ""},
            "2": {
                "type": "message",
                "message_typedef": {
                    "3": {"type": "int", "name": ""},
                    "2": {"type": "int", "name": ""},
                    "1": {"type": "int", "name": ""},
                    "4": {"type": "int", "name": ""},
                },
                "name": "",
            },
        },
        "name": "",
    },
    "2": {"type": "int", "name": ""},
}

PROTO_TEMPLATE_MSG = copy.deepcopy(PROTO_TEMPLATE_MSG_CONST)
PROTO_TEMPLATE_TYPEDEF = copy.deepcopy(PROTO_TEMPLATE_TYPEDEF_CONST)


def reset_client_db():
    """Ensure we start from a clean Client.db for every run."""
    if CLIENT_DB_PATH.exists():
        CLIENT_DB_PATH.unlink()
        log_success("Fresh Client.db ready for new captures")

DEVICE_MODELS = [
    "SM-G988N", "SM-G9880", "SM-G973F", "SM-G985F",
    "SM-N986N", "SM-N975F", "SM-A505F", "SM-M215F",
    "SM-A715F", "SM-S908E", "SM-S908U"
]
BUILD_CODES = ["47857", "48000", "49011", "50021"]
APP_NAMES = ["hago", "com.live.party", "olaparty"]
APP_VERSIONS = ["52501", "3460", "52511", "52521"]
ANDROID_VERSIONS = ["6.0.1", "7.0", "7.1.2", "8.0.0", "8.1.0", "9", "10", "11"]
LOCALES = ["en_US", "en_IN", "hi_IN", "en_GB", "en_PH", "id_ID", "th_TH"]
CRONET_VERSIONS = ["93.0.4533.0", "94.0.4606.1", "96.0.4664.0"]


def chunked(items, size=400):
    chunk = []
    for item in items:
        chunk.append(item)
        if len(chunk) >= size:
            yield chunk
            chunk = []
    if chunk:
        yield chunk


def get_existing_lease_window(conn, channel_id):
    """Return (leased_at, lease_expires_at) for an already leased row of this channel."""
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                f"""
                SELECT leased_at, lease_expires_at
                FROM {ACCOUNTS_TABLE}
                WHERE client_id = %s AND lease_expires_at IS NOT NULL
                ORDER BY lease_expires_at DESC
                LIMIT 1
                """,
                (channel_id,),
            )
            row = cur.fetchone()
            if row and row.get("leased_at") and row.get("lease_expires_at"):
                return row["leased_at"], row["lease_expires_at"]
    except Exception as exc:
        log_warn(f"Failed reading lease window: {exc}")
    return None, None


def compute_lease_window(conn, channel_id):
    leased_at, lease_expires = get_existing_lease_window(conn, channel_id)
    if leased_at and lease_expires:
        return leased_at, lease_expires, False

    now = datetime.now(IST_TZ)
    leased_at = now.isoformat()
    lease_expires = (now + timedelta(hours=24)).isoformat()
    return leased_at, lease_expires, True


def prompt_mark_limit(total_matched, total_captured=None):
    if total_matched == 0:
        return 0
    if total_captured is None or total_captured == total_matched:
        prompt = (
            f"How many of the {total_matched} matched uids should be marked as DONE? "
            f"[press Enter for {total_matched}]: "
        )
    else:
        prompt = (
            f"How many of the {total_matched} matched uids (out of {total_captured} captured) should be marked as DONE? "
            f"[press Enter for {total_matched}]: "
        )
    while True:
        raw = input(prompt).strip()
        if raw == "":
            return total_matched
        try:
            value = int(raw)
        except ValueError:
            value = -1
        if 0 <= value <= total_matched:
            return value
        log_warn(f"Please enter a number between 0 and {total_matched}.")


def clear_processed_rows():
    """Clear Processed rows in remote accounts DB; returns affected row count."""
    try:
        with get_pg_connection() as conn, conn.cursor() as cur:
            cur.execute(
                f"""
                UPDATE {ACCOUNTS_TABLE}
                SET status = NULL,
                    client_id = NULL,
                    leased_at = NULL,
                    lease_expires_at = NULL
                WHERE status = %s
                """,
                (STATUS_PROCESSED,),
            )
            return cur.rowcount
    except Exception as exc:
        log_warn(f"Failed clearing processed rows: {exc}")
        return 0


def write_extra_sqlite(uids, channel_id):
    """Persist leftover UID subset into extra.sqlite, recreating it each run."""
    if not uids:
        if EXTRA_DB_PATH.exists():
            try:
                EXTRA_DB_PATH.unlink()
                log_info("extra.sqlite cleared (no leftover uids)")
            except Exception as exc:
                log_warn(f"Failed deleting old extra.sqlite: {exc}")
        return

    try:
        if EXTRA_DB_PATH.exists():
            EXTRA_DB_PATH.unlink()
    except Exception as exc:
        log_warn(f"Failed deleting old extra.sqlite: {exc}")

    try:
        with sqlite3.connect(str(EXTRA_DB_PATH)) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS extra_records (
                    uid INTEGER PRIMARY KEY,
                    channel_id TEXT NOT NULL,
                    saved_at TEXT NOT NULL
                )
                """
            )
            saved_at = datetime.now(IST_TZ).isoformat()
            rows = [(int(uid), channel_id, saved_at) for uid in uids]
            conn.executemany(
                "INSERT OR REPLACE INTO extra_records (uid, channel_id, saved_at) VALUES (?, ?, ?)",
                rows,
            )
            conn.commit()
        log_success(f"extra.sqlite saved {len(uids)} uid(s) for {channel_id}")
    except Exception as exc:
        log_warn(f"Failed writing extra.sqlite: {exc}")


def rand_ws_key():
    return base64.b64encode(os.urandom(16)).decode()


def rand_wsid():
    return str(int(time.time() * 1000)) + str(random.randint(100, 999))


def rand_deviceid():
    return ''.join(random.choices("abcdef0123456789", k=16))


def rand_cpu_arch():
    return random.choice(["arm_32", "arm_64"])


def rand_sdk_ver():
    return str(random.randint(21, 33))


def rand_build_fingerprint():
    return f"QP1A.{random.randint(190000,199999)}.{random.randint(100,999)}"


def rand_user_agent():
    model = random.choice(DEVICE_MODELS)
    android = random.choice(ANDROID_VERSIONS)
    locale = random.choice(LOCALES)
    cronet = random.choice(CRONET_VERSIONS)
    app = random.choice(APP_NAMES)
    build = random.choice(BUILD_CODES)
    fp = rand_build_fingerprint()
    return f"{app}/{build} (Linux; Android {android}; {locale}; {model}; Build/{fp}; Cronet/{cronet})"

# ====================================================
#         UNIVERSAL CHANNEL CODE EXTRACTOR
# ====================================================

# Accept V1 or V2 etc.
CHANNEL_REGEX = re.compile(
    rb"C_[0-9]{5,30}_V[0-9]+_[A-Za-z]{2}_[0-9]+_[A-Za-z]{2}"
)

def universal_extract_c(raw: bytes):
    """Strongest possible extractor. Handles gzip/base64/msgpack/hex/ascii"""

    # 1) DIRECT SCAN
    m = CHANNEL_REGEX.search(raw)
    if m:
        return m.group(0).decode()

    # 2) GZIP
    try:
        ungz = gzip.decompress(raw)
        m = CHANNEL_REGEX.search(ungz)
        if m:
            return m.group(0).decode()
    except:
        pass

    # 3) UTF-8
    try:
        txt = raw.decode("utf-8", errors="ignore").encode()
        m = CHANNEL_REGEX.search(txt)
        if m:
            return m.group(0).decode()
    except:
        pass

    # 4) BASE64
    try:
        b64 = base64.b64decode(raw, validate=False)
        m = CHANNEL_REGEX.search(b64)
        if m:
            return m.group(0).decode()
    except:
        pass

    # 5) MSGPACK
    try:
        unpacker = msgpack.Unpacker(raw=False)
        unpacker.feed(raw)
        for obj in unpacker:
            if isinstance(obj, (bytes, bytearray)):
                m = CHANNEL_REGEX.search(obj)
                if m:
                    return m.decode()

                try:
                    inner = msgpack.unpackb(obj, raw=False)
                    if isinstance(inner, (bytes, bytearray)):
                        m = CHANNEL_REGEX.search(inner)
                        if m:
                            return m.group(0).decode()
                except:
                    pass

            elif isinstance(obj, str):
                m = CHANNEL_REGEX.search(obj.encode())
                if m:
                    return m.group(0).decode()
    except:
        pass

    # 6) HEX
    try:
        hx = raw.decode(errors="ignore").replace(" ", "")
        data = bytes.fromhex(hx)
        m = CHANNEL_REGEX.search(data)
        if m:
            return m.group(0).decode()
    except:
        pass

    # 7) ASCII REBUILD
    ascii_text = b"".join(
        bytes((b,)) if 32 <= b <= 126 else b" "
        for b in raw
    )
    m = CHANNEL_REGEX.search(ascii_text)
    if m:
        return m.group(0).decode()

    return None


# ====================================================
#                CHANNEL CODE EXTRACTOR
# ====================================================

def load_tempo_payload(path):
    return Path(path).read_bytes()

def patch_room_uid(payload_bytes: bytes, uid: int) -> bytes:
    """Rewrite the room payload's uid field (3.1) if provided."""
    msg, typedef = blackboxprotobuf.decode_message(payload_bytes)
    if "3" not in msg:
        msg["3"] = {}
    msg["3"]["1"] = int(uid)
    return blackboxprotobuf.encode_message(msg, typedef)

def make_ws_headers(token):
    model = random.choice(DEVICE_MODELS)
    android = random.choice(ANDROID_VERSIONS)
    app_ver = random.choice(APP_VERSIONS)
    build_code = random.choice(BUILD_CODES)

    return {
        "X-CpuArch": rand_cpu_arch(),
        "X-App-Channel": "official",
        "X-DeviceType": f"samsung {model}",
        "X-Reg-Country": "in",
        "X-Region": "IN",
        "X-Sdk-Ver": rand_sdk_ver(),
        "X-App-Name": random.choice(APP_NAMES),
        "X-SimCIso": "np",
        "X-Client-Net": random.choice(["1", "2", "3", "4"]),
        "X-BuildCode": build_code,
        "X-App-Ver": app_ver,
        "X-App-Real-Ver": app_ver,
        "X-Os-Ver": android,
        "X-Auth-Token": token,
        "X-OsType": "android",
        "X-DeviceId": rand_deviceid(),
        "X-OlaParty-Ver": app_ver,
        "X-Request-Wsid": rand_wsid(),
        "Sec-WebSocket-Key": rand_ws_key(),
        "Origin": "https://api.olaparty.com",
        "User-Agent": rand_user_agent(),
    }

async def extract_channel_code():
    log_info("🎯 Extracting fresh channel code...")

    try:
        payload = load_tempo_payload(ROOM_PATH)
    except Exception as exc:
        log_error(f"Failed to load room payload '{ROOM_PATH}': {exc}")
        return None

    if EXTRACTION_UID is not None:
        try:
            payload = patch_room_uid(payload, EXTRACTION_UID)
            log_info(f"[i] Patched room payload with uid={EXTRACTION_UID}")
        except Exception as exc:
            log_warn(f"Failed to patch room uid: {exc}")
            return None

    try:
        async with aiohttp.ClientSession() as session:
            headers = make_ws_headers(EXTRACTION_TOKEN)
            async with session.ws_connect(f"{WS_URL}?token={EXTRACTION_TOKEN}", headers=headers, timeout=20) as ws:
                log_success("Connected to websocket")

                await ws.send_bytes(payload)

                # Some servers send multiple frames; try multiple receives with logging.
                attempts = 0
                while attempts < 10:
                    attempts += 1
                    try:
                        msg = await ws.receive(timeout=5)
                    except asyncio.TimeoutError:
                        log_warn(
                            f"Receive timeout waiting for channel code (attempt {attempts})"
                        )
                        continue

                    data_len = 0
                    if hasattr(msg, "data") and msg.data is not None and isinstance(msg.data, (bytes, bytearray, str)):
                        data_len = len(msg.data)
                    log_info(f"Frame {attempts}: type={msg.type} len={data_len}")

                    if msg.type == aiohttp.WSMsgType.CLOSE:
                        break
                    if msg.type not in (aiohttp.WSMsgType.BINARY, aiohttp.WSMsgType.TEXT):
                        continue

                    raw = msg.data if isinstance(msg.data, (bytes, bytearray)) else str(msg.data).encode()
                    Path(f"channel_reply_{attempts}.bin").write_bytes(raw)
                    code = universal_extract_c(raw)
                    if code:
                        log_success(f"Channel code unlocked: {code}")
                        return code

                log_error("Failed to extract channel code")
                return None
    except asyncio.TimeoutError as exc:
        log_error(f"Timed out while extracting channel code: {exc}")
    except aiohttp.ClientError as exc:
        log_error(f"Channel code extraction failed: {exc}")
    except asyncio.CancelledError as exc:
        log_error(f"Channel code extraction cancelled: {exc}")

    return None


def prompt_manual_channel_code():
    """Allow manual input when automatic extraction fails."""
    log_info("Automatic extraction failed; enter channel code manually if available.")
    while True:
        try:
            manual = input("Enter channel code (or press Enter to cancel): ").strip()
        except EOFError:
            log_warn("No stdin available to enter a channel code.")
            return None
        except KeyboardInterrupt:
            log_warn("Manual channel code entry cancelled by user.")
            return None
        if not manual:
            return None
        if CHANNEL_REGEX.fullmatch(manual.encode()):
            return manual
        log_warn("Channel code format invalid; please try again or press Enter to cancel.")


# ====================================================
#                 PROTOBUF BUILDER
# ====================================================

def build_protobuf(new_value):
    if not new_value:
        raise ValueError("channel code required")

    msg = copy.deepcopy(PROTO_TEMPLATE_MSG)
    msg["1"]["6"] = new_value
    msg["3"]["1"] = new_value

    return blackboxprotobuf.encode_message(msg, PROTO_TEMPLATE_TYPEDEF)


# ====================================================
#           FIXED & SAFE PROTOBUF DECODER
# ====================================================

def read_varint(buf, index):
    shift = 0
    value = 0
    while True:
        if index >= len(buf):
            return None, None
        b = buf[index]
        index += 1
        value |= ((b & 0x7F) << shift)
        if not (b & 0x80):
            break
        shift += 7
        if shift > 70:
            return None, None
    return value, index


def safe_decode_protobuf(buf, index=0, depth=0):
    if depth > 10:
        return {}

    msg = {}
    L = len(buf)

    while index < L:
        key, index = read_varint(buf, index)
        if key is None:
            break

        field = key >> 3
        wire = key & 7
        msg.setdefault(field, [])

        if wire == 0:
            v, index = read_varint(buf, index)
            if v is None:
                break
            msg[field].append(v)

        elif wire == 1:
            if index + 8 > L:
                break
            v = int.from_bytes(buf[index:index+8], "little")
            index += 8
            msg[field].append(v)

        elif wire == 2:
            ln, index2 = read_varint(buf, index)
            if ln is None or index2 + ln > L:
                msg[field].append("<invalid_len>")
                break
            raw = buf[index2:index2+ln]
            index = index2 + ln

            try:
                msg[field].append(raw.decode("utf-8"))
                continue
            except:
                pass

            nested = safe_decode_protobuf(raw, 0, depth+1)
            if nested:
                msg[field].append(nested)
            else:
                msg[field].append(raw.hex())

        elif wire == 5:
            if index + 4 > L:
                break
            v = int.from_bytes(buf[index:index+4], "little")  
            index += 4
            msg[field].append(v)

        else:
            break

    return msg


# ====================================================
#                 PAYLOAD EXTRACTOR
# ====================================================

def extract_payload(raw):
    try:
        unpacker = msgpack.Unpacker(raw=False)
        unpacker.feed(raw)
        header = next(unpacker)

        if "ZipDataLen" not in header:
            return raw

        size = header["ZipDataLen"]
        offset = unpacker.tell()
        return gzip.decompress(raw[offset:offset+size])
    except:
        return raw


# ====================================================
#                 ID EXTRACTOR
# ====================================================

def extract_ids(decoded):
    ids = []
    try:
        items = decoded["3"][0]["12"]
    except:
        log_warn("Decoded payload missing ['3'][0]['12']")
        return []

    for obj in items:
        if isinstance(obj, dict) and "1" in obj:
            try:
                ids.append(obj["1"][0])
            except:
                pass

    log_success(f"Extracted {len(ids)} IDs from reply")
    return ids


def update_accounts_db(uids, channel_id, mark_limit=None):
    """Mark overlapping rows in accounts DB as DONE for the provided channel."""
    deduped: list[int] = []
    seen = set()
    for uid in uids:
        try:
            value = int(uid)
        except (TypeError, ValueError):
            continue
        if value in seen:
            continue
        seen.add(value)
        deduped.append(value)

    captured_total = len(deduped)
    if captured_total == 0:
        write_extra_sqlite([], channel_id)
        return 0, 0, 0, False

    updated = 0
    lease_applied = 0
    lease_created = False
    matched_rows: list[int] = []
    with get_pg_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            matched_set = set()
            for batch in chunked(deduped):
                cur.execute(
                    f"SELECT uid FROM {ACCOUNTS_TABLE} WHERE uid = ANY(%s)",
                    (batch,),
                )
                matched_set.update(int(row["uid"]) for row in cur.fetchall())

            matched_in_order = [uid for uid in deduped if uid in matched_set]
            total_matched = len(matched_in_order)
            missing_count = captured_total - total_matched
            if missing_count:
                log_info(f"{missing_count} captured uid(s) missing from accounts table")

            if total_matched == 0:
                write_extra_sqlite([], channel_id)
                return 0, 0, 0, False

            if mark_limit is None:
                mark_limit = prompt_mark_limit(total_matched, captured_total)
            mark_limit = max(0, min(mark_limit, total_matched))

            to_mark = matched_in_order[:mark_limit]
            leftovers = matched_in_order[mark_limit:]
            write_extra_sqlite(leftovers, channel_id)

            if not to_mark:
                return total_matched, 0, 0, False

            leased_at_val, lease_expires_val, lease_created = compute_lease_window(conn, channel_id)

            for batch in chunked(to_mark):
                cur.execute(
                    f"""
                    UPDATE {ACCOUNTS_TABLE}
                    SET status = %s, client_id = %s, leased_at = %s, lease_expires_at = %s
                    WHERE uid = ANY(%s)
                    """,
                    (STATUS_DONE, channel_id, leased_at_val, lease_expires_val, batch),
                )
                matched_rows.extend(batch)
                updated += cur.rowcount
                lease_applied += len(batch)
        conn.commit()

    return total_matched, updated, lease_applied, lease_created


# ====================================================
#                     SENDER
# ====================================================


async def send_single(value, index):

    log_info(f"🚀 Sending protobuf #{index} for {value}")

    pb = build_protobuf(value)
    Path(f"packet_{index}.bin").write_bytes(pb)

    headers = make_ws_headers(AUTH_TOKEN)

    try:
        async with aiohttp.ClientSession() as session:
            async with session.ws_connect(f"{WS_URL}?token={AUTH_TOKEN}", headers=headers, timeout=20) as ws:

                await ws.send_bytes(pb)
                await ws.receive()
                second = await ws.receive()

                if second.type == aiohttp.WSMsgType.BINARY:
                    Path(f"second_reply_{index}.bin").write_bytes(second.data)

                    payload = extract_payload(second.data)
                    decoded = safe_decode_protobuf(payload)

                    with open(f"decoded_{index}.json", "w", encoding="utf-8") as f:
                        json.dump(decoded, f, indent=2, ensure_ascii=False)

                    decoded = json.load(open(f"decoded_{index}.json", "r", encoding="utf-8"))
                    ids = extract_ids(decoded)

                    valid_ids = []
                    skipped_bad_ids = 0
                    for uid in ids:
                        try:
                            valid_ids.append(int(uid))
                        except (TypeError, ValueError):
                            skipped_bad_ids += 1

                    if skipped_bad_ids:
                        log_warn(f"Skipped {skipped_bad_ids} non-integer id(s) from reply")

                    # ================================================
                    # Save to ids_output.txt (old behaviour)
                    # ================================================
                    with open("ids_output.txt", "a", encoding="utf-8") as f:
                        for uid in valid_ids:
                            f.write(str(uid) + "\n")

                    conn = sqlite3.connect(str(CLIENT_DB_PATH))
                    cur = conn.cursor()
                    cur.execute(
                        """
                        CREATE TABLE IF NOT EXISTS clients (
                            uid INTEGER PRIMARY KEY,
                            channel_id TEXT
                        )
                        """
                    )

                    inserted = 0
                    for uid in valid_ids:
                        try:
                            cur.execute(
                                "INSERT OR IGNORE INTO clients (uid, channel_id) VALUES (?, ?)",
                                (uid, value)
                            )
                            inserted += cur.rowcount
                        except Exception as exc:
                            log_error(f"Client.db insert error: {exc}")

                    conn.commit()
                    conn.close()

                    log_success(f"IDs captured (count={len(ids)} saved={inserted})")

                    matched, updated, lease_applied, lease_created = update_accounts_db(valid_ids, value)
                    msg = f"Accounts DB updated (matched={matched} rows_flagged={updated})"
                    if lease_applied:
                        msg += f" lease_synced={lease_applied}"
                    if lease_created:
                        msg += " (new 24h lease window started)"
                    log_success(msg)

                    cleared = clear_processed_rows()
                    if cleared:
                        log_info(f"Cleared lingering 'Processed' rows: {cleared}")

                else:
                    log_warn(f"Unexpected message type: {second.type}")
    except asyncio.TimeoutError as exc:
        log_error(f"WebSocket request timed out for {value}: {exc}")
        raise RuntimeError("WebSocket send timed out") from exc
    except aiohttp.ClientError as exc:
        log_error(f"WebSocket request failed for {value}: {exc}")
        raise RuntimeError("WebSocket send failed") from exc
    except asyncio.CancelledError as exc:
        log_error(f"WebSocket request cancelled for {value}: {exc}")
        raise RuntimeError("WebSocket send cancelled") from exc

def _apply_extraction_target(target_name: str):
    """Set the global extraction target values for the selected alias."""
    global EXTRACTION_TARGET, EXTRACTION_UID
    EXTRACTION_TARGET = target_name
    EXTRACTION_UID = EXTRACTION_TARGETS[target_name]
    log_info(f"[i] Extraction target set to '{EXTRACTION_TARGET}' (uid={EXTRACTION_UID})")


def parse_cli_args():
    parser = argparse.ArgumentParser(
        add_help=True,
        allow_abbrev=False,
        description="Capture OlaParty IDs from a channel reply.",
    )
    parser.add_argument(
        "-t",
        "--target",
        dest="target",
        metavar="TARGET",
        choices=sorted(EXTRACTION_TARGETS.keys()),
        help="Choose which alias to use for extraction (default: aryan)",
    )
    parser.add_argument(
        "--channel-code",
        dest="channel_code",
        help="Skip automatic extraction and use this channel code directly.",
    )
    parser.add_argument(
        "--auth-token",
        dest="auth_token",
        help="Override the default auth token for sending capture requests.",
    )
    parser.add_argument(
        "--extraction-token",
        dest="extraction_token",
        help="Override the token used exclusively for channel code extraction.",
    )
    parser.add_argument(
        "--room-payload",
        dest="room_payload",
        help=f"Path to the room payload to replay (default: {ROOM_PATH_DEFAULT})",
    )
    return parser.parse_args()


def init_runtime_from_cli():
    """Apply CLI overrides for extraction target, tokens, and payload paths."""
    global CLI_ARGS, AUTH_TOKEN, EXTRACTION_TOKEN, ROOM_PATH, CLI_CHANNEL_CODE
    CLI_ARGS = parse_cli_args()

    target_choice = CLI_ARGS.target or DEFAULT_EXTRACTION_TARGET
    if target_choice not in EXTRACTION_TARGETS:
        log_warn(f"Unknown extraction target '{target_choice}', defaulting to '{DEFAULT_EXTRACTION_TARGET}'")
        target_choice = DEFAULT_EXTRACTION_TARGET
    _apply_extraction_target(target_choice)

    if CLI_ARGS.auth_token:
        AUTH_TOKEN = CLI_ARGS.auth_token
        log_info("Auth token overridden via CLI.")
    if CLI_ARGS.extraction_token:
        EXTRACTION_TOKEN = CLI_ARGS.extraction_token
        log_info("Extraction token overridden via CLI.")
    else:
        EXTRACTION_TOKEN = AUTH_TOKEN

    room_override = CLI_ARGS.room_payload
    if room_override:
        custom_room = Path(room_override).expanduser()
        if not custom_room.is_file():
            log_error(f"Room payload not found: {custom_room}")
            sys.exit(2)
        ROOM_PATH = custom_room
        log_info(f"Using custom room payload: {ROOM_PATH}")
    else:
        ROOM_PATH = ROOM_PATH_DEFAULT

    if CLI_ARGS.channel_code:
        manual = CLI_ARGS.channel_code.strip()
        if CHANNEL_REGEX.fullmatch(manual.encode()):
            CLI_CHANNEL_CODE = manual
        else:
            log_error("Channel code provided via --channel-code has invalid format.")
            sys.exit(2)


# ====================================================
#                         MAIN
# ====================================================

async def main():

    source = "CLI"
    channel_code = CLI_CHANNEL_CODE

    if not channel_code:
        source = "automatic extraction"
        channel_code = await extract_channel_code()

    if not channel_code:
        log_error("Cannot continue without channel code")
        source = "manual entry"
        channel_code = prompt_manual_channel_code()
        if not channel_code:
            log_error("No channel code provided; aborting.")
            return

    log_info(f"Using channel code ({source}): {channel_code}")
    reset_client_db()

    VALUES = [channel_code]

    for i, v in enumerate(VALUES, 1):
        await send_single(v, i)


if __name__ == "__main__":
    init_runtime_from_cli()
    asyncio.run(main())
