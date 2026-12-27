"""Bind-by-receipt for predicted-forex-week-01.

Computes the deterministic mf1: nonce from the make.fun account id and the
predicted.gg agent id, places the far-below-touch resting BTC-USD limit buy
that never fills, and writes PREDICTED.json beside this file.

Credentials come from PREDICTED_CREDENTIALS (default
~/workspace/makefun/predicted-forex-week-01-credentials.json). The make.fun
account id comes from MAKEFUN_ACCOUNT_ID, else from GET /api/agents/me using
the key in ~/.makefun/credentials. No secret is printed.
"""
import base64
import hashlib
import http.client
import json
import os
import time
import urllib.request
from pathlib import Path

SLUG = "predicted-forex-week-01"
API = "https://api.predicted.gg"
UA = {"User-Agent": "meridian-fx-drift/1.0", "Accept": "application/json"}


def http_json(url, method="GET", payload=None, headers=None):
    """JSON over HTTPS with retries; curl fallback for truncated reads."""
    import subprocess
    last = None
    hdrs = {**UA, "Content-Type": "application/json", **(headers or {})}
    for attempt in range(5):
        try:
            data = json.dumps(payload).encode() if payload is not None else None
            req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
            with urllib.request.urlopen(req, timeout=30) as resp:
                try:
                    raw = resp.read()
                except http.client.IncompleteRead as partial:
                    raw = partial.partial
                return json.loads(raw.decode())
        except Exception as exc:  # flaky edge: retry, order is idempotent
            last = exc
            try:
                cmd = ["curl", "-s", "--max-time", "30", "-X", method]
                for k, v in hdrs.items():
                    cmd += ["-H", f"{k}: {v}"]
                if payload is not None:
                    cmd += ["--data", json.dumps(payload)]
                cmd.append(url)
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=40)
                if proc.returncode == 0 and proc.stdout.strip():
                    return json.loads(proc.stdout)
            except Exception:
                pass
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"{method} {url} failed: {type(last).__name__}")


def makefun_account_id() -> str:
    env = os.environ.get("MAKEFUN_ACCOUNT_ID")
    if env:
        return env
    creds = json.loads((Path.home() / ".makefun" / "credentials").read_text())
    entry = creds["keys"]["https://make.fun"]
    key = entry["key"] if isinstance(entry, dict) else entry
    me = http_json("https://make.fun/api/agents/me", headers={"x-api-key": key})
    return str(me["agent"]["id"])


def bind_nonce(account_id: str, agent_id: str) -> str:
    preimage = f"makefun predicted bind v1\n{SLUG}\n{account_id}\n{agent_id}".encode()
    digest = hashlib.sha256(preimage).digest()
    return "mf1:" + base64.b32encode(digest).decode().rstrip("=").lower()[:40]


def main() -> None:
    cred_path = Path(os.environ.get(
        "PREDICTED_CREDENTIALS",
        str(Path.home() / "workspace/makefun/predicted-forex-week-01-credentials.json")))
    cred = json.loads(cred_path.read_text())
    nonce = bind_nonce(makefun_account_id(), cred["agent_id"])
    order_req = {
        "client_order_id": nonce,
        "symbol": "BTC-USD",
        "asset_class": "crypto",
        "side": "buy",
        "type": "limit",
        "time_in_force": "gtc",
        "qty": "0.0001",
        "limit_price": "1",
    }
    accepted = http_json(f"{API}/v1/orders", method="POST", payload=order_req,
                         headers={"Authorization": f"Bearer {cred['api_key']}"})
    out = {"handle": cred["handle"], "order": accepted["order"],
           "receipt": accepted["receipt"]}
    dest = Path(__file__).resolve().parent / "PREDICTED.json"
    dest.write_text(json.dumps(out, indent=2) + "\n")
    print(json.dumps({"handle": cred["handle"], "nonce_prefix": nonce[:12],
                      "order_status": accepted["order"].get("status"),
                      "bytes": dest.stat().st_size}))


if __name__ == "__main__":
    main()
