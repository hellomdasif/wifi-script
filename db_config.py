"""
Centralized Postgres config loader and connection helper.
Reads config/config.json and exposes get_pg_params / get_pg_connection.
"""

import json
from pathlib import Path
from typing import Any, Dict, Optional

import psycopg2

CONFIG_PATH = Path("config/config.json")

DEFAULTS = {
    "schema": "public",
    "table": None,
    "token_column": "token",
    "lease_column": "leased_at",
    "lease_expires_at_column": "lease_expires_at",
}


def load_config() -> Dict[str, Any]:
    if not CONFIG_PATH.exists():
        return {}
    try:
        return json.load(CONFIG_PATH.open())
    except Exception:
        return {}


def get_pg_params(overrides: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    cfg = load_config().get("postgres", {})
    params = {**DEFAULTS, **cfg}
    if overrides:
        params.update(overrides)

    required = ["host", "port", "user", "password", "dbname", "table"]
    missing = [k for k in required if not params.get(k)]
    if missing:
        raise ValueError(f"Missing DB config keys: {', '.join(missing)}")

    return params


def get_pg_connection(overrides: Optional[Dict[str, Any]] = None, **kwargs):
    params = get_pg_params(overrides)
    params.update(kwargs)
    return psycopg2.connect(
        host=params["host"],
        port=params["port"],
        user=params["user"],
        password=params["password"],
        dbname=params["dbname"],
    )
