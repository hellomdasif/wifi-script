"""
Quickly test proxies listed in proxy/ip.txt.
Each line format: host:port:username:password
"""

from __future__ import annotations

import argparse
import sys
from typing import Iterable, Tuple

import requests
from requests import RequestException
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry


def iter_proxies(path: str) -> Iterable[Tuple[str, str, str, str]]:
    """Yield (host, port, user, password) tuples from the proxy list file."""
    with open(path, "r", encoding="utf-8") as fh:
        for raw in fh:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split(":")
            if len(parts) != 4:
                print(f"Skipping malformed line: {line}", file=sys.stderr)
                continue
            host, port, user, password = parts
            yield host, port, user, password


def make_session(retries: int) -> requests.Session:
    """Create a requests session with basic retry logic."""
    session = requests.Session()
    if retries > 0:
        retry = Retry(
            total=retries,
            backoff_factor=0.5,
            status_forcelist=(429, 500, 502, 503, 504),
            allowed_methods=frozenset(["GET"]),
        )
        adapter = HTTPAdapter(max_retries=retry)
        session.mount("http://", adapter)
        session.mount("https://", adapter)
    return session


def test_proxy(
    host: str,
    port: str,
    user: str,
    password: str,
    url: str,
    timeout: float,
    retries: int,
) -> str:
    """Return a short result string for one proxy."""
    proxy_uri = f"http://{user}:{password}@{host}:{port}"
    proxies = {"http": proxy_uri, "https": proxy_uri}
    session = make_session(retries)
    try:
        resp = session.get(url, proxies=proxies, timeout=timeout)
        resp.raise_for_status()
        return f"OK    {host}:{port} -> {resp.text.strip()}"
    except RequestException as exc:
        return f"FAIL  {host}:{port} -> {exc}"


def main() -> int:
    parser = argparse.ArgumentParser(description="Test proxies from a file.")
    parser.add_argument(
        "-f",
        "--file",
        default="proxy/ip.txt",
        help="Path to proxy list file (default: proxy/ip.txt)",
    )
    parser.add_argument(
        "-u",
        "--url",
        default="https://ipv4.webshare.io/",
        help="URL to test through the proxy (default: https://ipv4.webshare.io/)",
    )
    parser.add_argument(
        "-t",
        "--timeout",
        type=float,
        default=8.0,
        help="Request timeout in seconds (default: 8.0)",
    )
    parser.add_argument(
        "-r",
        "--retries",
        type=int,
        default=1,
        help="Number of retries for transient errors (default: 1)",
    )
    args = parser.parse_args()

    any_proxies = False
    for host, port, user, password in iter_proxies(args.file):
        any_proxies = True
        result = test_proxy(
            host,
            port,
            user,
            password,
            args.url,
            args.timeout,
            args.retries,
        )
        print(result)

    if not any_proxies:
        print("No proxies found to test.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
