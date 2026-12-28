#!/usr/bin/env python3
"""Self-hosted Solana token price and liquidity API.

  python3 server.py                     # public Solana RPC, no key
  NLN_API_KEY=... python3 server.py     # NoLimitNodes RPC
  SOLANA_RPC_URL=... python3 server.py  # any other Solana RPC

Listens on 127.0.0.1:8080. Standard library only (Python 3.9+).
"""
from __future__ import annotations

import argparse
import json
import logging
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import solana_pools as sp

log = logging.getLogger("token_api")
OPENAPI = Path(__file__).with_name("openapi.json")


class Cache:
    """Keeps answers for a few seconds. Requests for the same key wait for one lookup."""

    def __init__(self, ttl: float):
        self.ttl, self.data, self.locks, self.lock = ttl, {}, {}, threading.Lock()

    def get(self, key, make):
        with self.lock:
            if len(self.data) > 2000:
                self.data.clear()
                self.locks.clear()
            key_lock = self.locks.setdefault(key, threading.Lock())
        with key_lock:
            hit = self.data.get(key)
            if hit and time.monotonic() - hit[0] < self.ttl:
                return hit[1]
            value = make()
            self.data[key] = (time.monotonic(), value)
            return value


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def number(query: dict, name: str, default: float) -> float:
    try:
        value = float(query.get(name, default))
    except ValueError:
        value = -1.0
    if not 0 <= value < float("inf"):
        raise ApiError(400, f"{name} must be a number of 0 or more")
    return value


class Handler(BaseHTTPRequestHandler):
    server_version = "solana-token-api"

    def do_GET(self):
        url = urlsplit(self.path)
        query = {k: v[-1] for k, v in parse_qs(url.query).items()}
        try:
            self.reply(200, self.route([p for p in url.path.split("/") if p], query))
        except ApiError as e:
            self.reply(e.status, {"error": str(e)})
        except sp.NotFound as e:
            self.reply(404, {"error": str(e)})
        except ValueError as e:
            self.reply(400, {"error": str(e)})
        except sp.RpcError as e:
            self.reply(502, {"error": f"Solana RPC: {e}"})
        except BrokenPipeError:
            pass
        except Exception:
            log.exception("request failed")
            self.reply(500, {"error": "internal error"})

    def route(self, parts: list, query: dict):
        rpc, cache = self.server.rpc, self.server.cache
        if parts == ["health"]:
            return {"status": "ok"}
        if parts == ["openapi.json"]:
            return json.loads(OPENAPI.read_text())
        if len(parts) == 2 and parts[0] in ("tokens", "pools"):
            if not sp.is_pubkey(parts[1]):
                raise ApiError(400, "not a Solana address")
            if parts[0] == "pools":
                return cache.get(tuple(parts), lambda: sp.get_pool(rpc, parts[1]))
            least, limit = number(query, "min_liquidity_usd", 1000), int(number(query, "limit", 20))
            token = cache.get(tuple(parts), lambda: sp.get_token(rpc, parts[1]))
            return {**token, "pools": [p for p in token["pools"] if p["liquidity_usd"] >= least][:limit]}
        raise ApiError(404, "try /tokens/{mint}, /pools/{address}, /health or /openapi.json")

    def reply(self, status: int, body: dict):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, fmt, *args):
        log.info(fmt, *args)


def make_server(host: str, port: int, rpc, ttl: float = 5.0) -> ThreadingHTTPServer:
    srv = ThreadingHTTPServer((host, port), Handler)
    srv.rpc, srv.cache = rpc, Cache(ttl)
    return srv


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Self-hosted Solana token price and liquidity API")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--cache", type=float, default=5.0, help="seconds to keep an answer (default 5)")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    server = make_server(args.host, args.port, sp.Rpc(), args.cache)
    print(f"http://{args.host}:{args.port}/tokens/DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
