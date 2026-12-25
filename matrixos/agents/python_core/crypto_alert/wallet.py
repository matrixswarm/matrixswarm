"""Read-only Bitcoin mainnet (Esplora) and Nano (node RPC) address statistics."""
from __future__ import annotations

import hashlib
import re
import requests
from urllib.parse import urlsplit


ADDRESS_RE = re.compile(r"^(?:[13][a-km-zA-HJ-NP-Z1-9]{25,34}|bc1[ac-hj-np-z02-9]{11,87})$")
DEFAULT_API = "https://blockstream.info/api"
NANO_ALPHABET = "13456789abcdefghijkmnopqrstuwxyz"
NANO_ADDRESS_RE = re.compile(
    r"^(?:nano_|xrb_)[13][13456789abcdefghijkmnopqrstuwxyz]{59}$"
)
DEFAULT_NANO_RPC = "https://node.somenano.com/proxy"


def validate_api_url(value):
    url = str(value).strip().rstrip("/")
    parsed = urlsplit(url)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username
            or parsed.password or parsed.query or parsed.fragment):
        raise ValueError("Bitcoin explorer must be an HTTPS Esplora API URL")
    return url


def validate_address(address):
    address = str(address).strip()
    if not ADDRESS_RE.fullmatch(address):
        raise ValueError("Enter a Bitcoin mainnet public address (1…, 3…, or bc1…)")
    return address


def parse_address_stats(data, address):
    if not isinstance(data, dict) or data.get("address") != address:
        raise ValueError("Explorer returned a different address")
    result = {}
    for source, prefix in (("chain_stats", "confirmed"), ("mempool_stats", "pending")):
        stats = data.get(source)
        if not isinstance(stats, dict):
            raise ValueError("Explorer response has no address statistics")
        for name in ("funded_txo_sum", "spent_txo_sum", "tx_count"):
            value = stats.get(name)
            if type(value) is not int or value < 0:
                raise ValueError("Explorer returned invalid Bitcoin amounts")
        result[prefix + "_sats"] = stats["funded_txo_sum"] - stats["spent_txo_sum"]
        result[prefix + "_tx_count"] = stats["tx_count"]
    if result["confirmed_sats"] < 0:
        raise ValueError("Explorer returned a negative confirmed balance")
    return result


def fetch_address(address, api_url=DEFAULT_API):
    address = validate_address(address)
    url = validate_api_url(api_url) + "/address/" + address
    with requests.get(url, timeout=(5, 10), stream=True,
                      allow_redirects=False) as response:
        response.raise_for_status()
        if response.status_code != 200:
            raise ValueError("Explorer did not return address statistics")
        chunks, size = [], 0
        for chunk in response.iter_content(8192):
            size += len(chunk)
            if size > 65536:
                raise ValueError("Explorer response is too large")
            chunks.append(chunk)
        import json
        return parse_address_stats(json.loads(b"".join(chunks)), address)


def validate_nano_address(address):
    address = str(address).strip()
    if not NANO_ADDRESS_RE.fullmatch(address):
        raise ValueError("Enter a Nano public address (nano_… or xrb_…)")
    prefix = "nano_" if address.startswith("nano_") else "xrb_"
    value = 0
    for char in address[len(prefix):]:
        value = (value << 5) | NANO_ALPHABET.index(char)
    public_key = (value >> 40).to_bytes(32, "big")
    checksum = (value & 0xFFFFFFFFFF).to_bytes(5, "big")
    if hashlib.blake2b(public_key, digest_size=5).digest()[::-1] != checksum:
        raise ValueError("Nano address checksum is invalid")
    return address


def validate_nano_rpc_url(value):
    url = str(value).strip().rstrip("/")
    parsed = urlsplit(url)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username
            or parsed.password or parsed.query or parsed.fragment):
        raise ValueError("Nano node must be an HTTPS RPC URL")
    return url


def parse_nano_account(data, address):
    if not isinstance(data, dict):
        raise ValueError("Nano node returned no account statistics")
    if data.get("error") == "Account not found":
        return {"asset": "XNO", "confirmed_raw": 0, "pending_raw": 0,
                "confirmed_tx_count": 0, "pending_tx_count": 0}
    if data.get("error"):
        raise ValueError("Nano node returned an error")
    # Node RPC returns amounts and counts as decimal strings. With
    # include_confirmed the confirmed_* fields exclude unconfirmed blocks.
    def amount(name):
        value = data.get(name)
        if not isinstance(value, str) or not value.isdigit():
            raise ValueError("Nano node returned invalid account amounts")
        return int(value)
    balance = amount("confirmed_balance")
    height = amount("confirmed_height")
    receivable = amount("receivable") if "receivable" in data else 0
    return {"asset": "XNO", "confirmed_raw": balance, "pending_raw": receivable,
            "confirmed_tx_count": height, "pending_tx_count": 0}


def _nano_post(url, body):
    with requests.post(url, json=body, timeout=(5, 10), stream=True,
                       allow_redirects=False) as response:
        response.raise_for_status()
        if response.status_code != 200:
            raise ValueError("Nano node did not return account statistics")
        chunks, size = [], 0
        for chunk in response.iter_content(8192):
            size += len(chunk)
            if size > 65536:
                raise ValueError("Nano node response is too large")
            chunks.append(chunk)
        import json
        return json.loads(b"".join(chunks))


def fetch_nano_account(address, rpc_url=DEFAULT_NANO_RPC):
    address = validate_nano_address(address)
    url = validate_nano_rpc_url(rpc_url)
    body = {"action": "account_info", "account": address,
            "receivable": "true", "include_confirmed": "true"}
    data = _nano_post(url, body)
    stats = parse_nano_account(data, address)
    if data.get("error") == "Account not found":
        # An account that was never opened can still have XNO sent to it and
        # not received yet; account_info has no amounts for it, account_balance
        # does.
        balance = _nano_post(url, {"action": "account_balance", "account": address})
        if not isinstance(balance, dict) or balance.get("error"):
            raise ValueError("Nano node returned an error")
        waiting = balance.get("receivable", balance.get("pending", "0"))
        if not isinstance(waiting, str) or not waiting.isdigit():
            raise ValueError("Nano node returned invalid account amounts")
        stats["pending_raw"] = int(waiting)
    return stats
