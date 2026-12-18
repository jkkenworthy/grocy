"""Outgoing webhooks (label printer)."""

from __future__ import annotations

import json
import logging
import urllib.parse
import urllib.request

log = logging.getLogger(__name__)


def run_webhook(url: str, data: dict, as_json: bool = True, timeout: float = 10.0):
    if not url:
        return
    if as_json:
        body = json.dumps(data, default=str).encode()
        headers = {"Content-Type": "application/json"}
    else:
        body = urllib.parse.urlencode({k: v if isinstance(v, str) else json.dumps(v, default=str) for k, v in data.items()}).encode()
        headers = {"Content-Type": "application/x-www-form-urlencoded"}
    try:
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=timeout):
            pass
    except Exception as ex:  # A failing printer must not break stock bookings
        log.warning("Webhook %s failed: %s", url, ex)
