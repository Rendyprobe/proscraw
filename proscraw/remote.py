import json
from typing import Optional
from urllib.parse import urljoin

import requests


def _try_fetch_json(url: str) -> Optional[object]:
    try:
        resp = requests.get(url, timeout=5)
        resp.raise_for_status()
        return resp.json()
    except (requests.RequestException, json.JSONDecodeError):
        return None


def resolve_ws_endpoint(raw: Optional[str]) -> Optional[str]:
    """
    Terima:
    - ws://... (langsung dipakai)
    - http://host:port -> ambil /json/version dan gunakan webSocketDebuggerUrl
    - http://host:port/json atau /json/version -> gunakan webSocketDebuggerUrl
    - jika response list (halaman), pakai webSocketDebuggerUrl item pertama
    - host:port tanpa skema -> diasumsikan http://host:port
    """
    if not raw:
        return None

    raw = raw.strip()

    if not raw.startswith(("http://", "https://", "ws://", "wss://")) and ":" in raw:
        raw = "http://" + raw

    if raw.startswith("ws://") or raw.startswith("wss://"):
        return raw

    if raw.startswith("http://") or raw.startswith("https://"):
        roots = [raw]
        if "localhost" in raw:
            roots.append(raw.replace("localhost", "127.0.0.1"))

        for root in roots:
            url = root
            if url.endswith("/json"):
                url = url
            elif url.endswith("/json/version"):
                url = url
            else:
                url = urljoin(url if url.endswith("/") else url + "/", "json/version")

            data = _try_fetch_json(url)
            if not data and "127.0.0.1" in url:
                data = _try_fetch_json(url.replace("127.0.0.1", "localhost"))
            if not data:
                continue

            if isinstance(data, dict) and "webSocketDebuggerUrl" in data:
                return data["webSocketDebuggerUrl"]
            if isinstance(data, list) and data and isinstance(data[0], dict):
                ws = data[0].get("webSocketDebuggerUrl")
                if ws:
                    return ws

    return None
