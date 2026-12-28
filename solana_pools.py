"""Read Solana token prices and liquidity straight from DEX pool accounts.

Covers pump.fun bonding curves, PumpSwap, Raydium (AMM v4, CPMM, CLMM), Orca Whirlpools and
Meteora DLMM, for pools paired with SOL, USDC or USDT.
Standard library only (Python 3.9+). Read-only: it never signs or sends a transaction.

  python3 solana_pools.py <MINT>      # print one token as JSON
"""
from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import struct
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

WSOL = "So11111111111111111111111111111111111111112"
USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
USDT = "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB"
QUOTES = {WSOL: "SOL", USDC: "USDC", USDT: "USDT"}

PUMPSWAP = "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA"
PUMP = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"
CURVE_DISC = hashlib.sha256(b"account:BondingCurve").digest()[:8]
METAPLEX = "metaqbxxUerdq28cj1RbAWkYQm3ybzjb6a8bt518x1s"
TOKEN_PROGRAMS = ("TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA", "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb")

# dex -> (program, account size, offset of mint A, offset of mint B)
DEXES = {
    "raydium-amm-v4": ("675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8", 752, 400, 432),
    "raydium-cpmm": ("CPMMoo8L3F4NbTegBCKVNunggL7H1ZpdTHKxQB5qKP1C", 637, 168, 200),
    "raydium-clmm": ("CAMMCzo5YL8w4VFF8KVHrK22GGUsp5VTaW7grrKgrWqK", 1544, 73, 105),
    "orca-whirlpool": ("whirLbMiicVdio4qvUfM5KAg6Ct8VwpYzGff3uctyCc", 653, 101, 181),
    "meteora-dlmm": ("LBUZKhRxPF3XUpBCjp4YzTKgLccjZhTSDM9YuVaPwxo", 904, 88, 120),
    "pumpswap": (PUMPSWAP, None, 43, 75),
}
BY_PROGRAM = {v[0]: k for k, v in DEXES.items()}
SOL_USD_POOL = "Czfq3xZZDmsdGdUyrNLtRhGc47cXcZtLG4crryfu44zE"  # Orca SOL/USDC, used for USD values

NLN_RPC = "https://rpc.mainnet.solana.nolimitnodes.com"
PUBLIC_RPC = "https://api.mainnet.solana.com"
B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


# ---------------------------------------------------------------- base58 and PDAs

def b58encode(b: bytes) -> str:
    n, out = int.from_bytes(b, "big"), ""
    while n:
        n, r = divmod(n, 58)
        out = B58[r] + out
    return "1" * (len(b) - len(b.lstrip(b"\0"))) + out


def b58decode(s: str) -> bytes:
    n = 0
    for ch in s:
        n = n * 58 + B58.index(ch)
    body = n.to_bytes((n.bit_length() + 7) // 8, "big") if n else b""
    return b"\0" * (len(s) - len(s.lstrip("1"))) + body


def is_pubkey(s: str) -> bool:
    try:
        return 32 <= len(s) <= 44 and len(b58decode(s)) == 32
    except ValueError:
        return False


_P = 2**255 - 19
_D = -121665 * pow(121666, -1, _P) % _P


def _on_curve(b: bytes) -> bool:
    y = (int.from_bytes(b, "little") & (2**255 - 1)) % _P
    u, v = (y * y - 1) % _P, (_D * y * y + 1) % _P
    x2 = u * pow(v, -1, _P) % _P
    return x2 == 0 or pow(x2, (_P - 1) // 2, _P) == 1


def pda(seeds: list, program: str) -> str:
    for bump in range(255, -1, -1):
        h = hashlib.sha256(b"".join(seeds) + bytes([bump]) + b58decode(program) + b"ProgramDerivedAddress").digest()
        if not _on_curve(h):
            return b58encode(h)
    raise ValueError("no PDA found")


def pumpswap_pool_address(mint: str) -> str:
    """The canonical SOL pool a graduated pump.fun coin migrates to."""
    authority = pda([b"pool-authority", b58decode(mint)], PUMP)
    return pda([b"pool", b"\0\0", b58decode(authority), b58decode(mint), b58decode(WSOL)], PUMPSWAP)


# ---------------------------------------------------------------- RPC

class RpcError(Exception):
    pass


class NotFound(Exception):
    pass


class Rpc:
    def __init__(self, url: str | None = None, retries: int = 4):
        key = os.environ.get("NLN_API_KEY", "").strip()
        self.headers = {"Content-Type": "application/json", "User-Agent": "dexscreener-api-alternative/1.0"}
        self.url = url or os.environ.get("SOLANA_RPC_URL") or (NLN_RPC if key else PUBLIC_RPC)
        if key and self.url == NLN_RPC:  # never send the key to another host
            self.headers["x-api-key"] = key
        self.retries = retries

    def call(self, method: str, params: list, retries: int | None = None):
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
        retries = retries or self.retries
        for attempt in range(retries):
            last = attempt == retries - 1
            try:
                with urllib.request.urlopen(urllib.request.Request(self.url, body, self.headers), timeout=20) as r:
                    out = json.load(r)
            except urllib.error.HTTPError as e:
                if last or (e.code != 429 and e.code < 500):
                    raise RpcError(f"{method}: HTTP {e.code}") from None
                wait = e.headers.get("Retry-After") or ""
                time.sleep(min(float(wait), 10) if wait.isdigit() else 0.5 * 2**attempt)
                continue
            except (OSError, ValueError) as e:
                if last:
                    raise RpcError(f"{method}: {e}") from None
                time.sleep(0.5 * 2**attempt)
                continue
            if "error" in out:
                raise RpcError(f"{method}: {out['error'].get('message')}")
            return out["result"]

    def accounts(self, keys: list) -> dict:
        """address -> (owner program, raw bytes). Missing accounts are left out."""
        chunks = [keys[i:i + 100] for i in range(0, len(keys), 100)]
        opts = {"encoding": "base64", "commitment": "confirmed"}
        with ThreadPoolExecutor(4) as pool:
            results = list(pool.map(lambda c: self.call("getMultipleAccounts", [c, opts])["value"], chunks))
        return {k: (a["owner"], base64.b64decode(a["data"][0]))
                for chunk, res in zip(chunks, results) for k, a in zip(chunk, res) if a}


# ---------------------------------------------------------------- decoding

def _key(b: bytes, off: int) -> str:
    return b58encode(b[off:off + 32])


def _u64(b: bytes, off: int) -> int:
    return struct.unpack_from("<Q", b, off)[0]


def _u128(b: bytes, off: int) -> int:
    return int.from_bytes(b[off:off + 16], "little")


def decode_pool(program: str, address: str, b: bytes) -> dict:
    """Mints, vaults and price inputs of one pool.

    `ratio` is raw B units per raw A unit for pools that store a price. Pools priced by their
    balances have ratio None, and `owed` holds amounts in the vaults that belong to nobody's liquidity.
    """
    dex = BY_PROGRAM.get(program)
    if not dex:
        raise ValueError(f"{address} is not a supported pool")
    _, size, a, m = DEXES[dex]
    if len(b) != size if size else (len(b) < 211 or b[:8] != hashlib.sha256(b"account:Pool").digest()[:8]):
        raise ValueError(f"{address} is not a {dex} pool")
    out = {"address": address, "dex": dex, "mint_a": _key(b, a), "mint_b": _key(b, m), "ratio": None,
           "owed": (0, 0), "extra_b": 0}
    if dex == "raydium-amm-v4":
        out.update(vault_a=_key(b, 336), vault_b=_key(b, 368), owed=(_u64(b, 192), _u64(b, 200)))
    elif dex == "raydium-cpmm":  # protocol, fund and creator fees
        out.update(vault_a=_key(b, 72), vault_b=_key(b, 104),
                   owed=(_u64(b, 341) + _u64(b, 357) + _u64(b, 397), _u64(b, 349) + _u64(b, 365) + _u64(b, 405)))
    elif dex == "raydium-clmm":
        out.update(vault_a=_key(b, 137), vault_b=_key(b, 169), ratio=(_u128(b, 253) / 2**64) ** 2)
    elif dex == "orca-whirlpool":
        out.update(vault_a=_key(b, 133), vault_b=_key(b, 213), ratio=(_u128(b, 65) / 2**64) ** 2)
    elif dex == "meteora-dlmm":
        active_id, bin_step = struct.unpack_from("<iH", b, 76)
        try:
            ratio = math.exp(active_id * math.log1p(bin_step / 10_000))
        except OverflowError:
            ratio = 0.0
        out.update(vault_a=_key(b, 152), vault_b=_key(b, 184), ratio=ratio)
    else:  # pumpswap; virtual quote reserves are signed and only on newer accounts
        out.update(vault_a=_key(b, 139), vault_b=_key(b, 171),
                   extra_b=int.from_bytes(b[245:261], "little", signed=True) if len(b) >= 261 else 0)
    return out


def price_pool(p: dict, raw_a: int, raw_b: int, dec_a: int, dec_b: int) -> dict:
    """Price of A in B, and both balances, in whole tokens."""
    raw_a, raw_b = max(raw_a - p["owed"][0], 0), max(raw_b - p["owed"][1], 0)
    ratio = p["ratio"]
    if ratio is None:
        ratio = (raw_b + p["extra_b"]) / raw_a if raw_a else 0.0
    return {"a_per_b": ratio * 10.0 ** (dec_a - dec_b), "amount_a": raw_a / 10**dec_a, "amount_b": raw_b / 10**dec_b}


def view(p: dict, q: dict, mint: str, sol_usd: float) -> dict | None:
    """One pool from the point of view of `mint`. None if the pool is empty."""
    base_is_a = p["mint_a"] == mint
    price = q["a_per_b"] if base_is_a else (1 / q["a_per_b"] if q["a_per_b"] else 0.0)
    base, quote = (q["amount_a"], q["amount_b"]) if base_is_a else (q["amount_b"], q["amount_a"])
    if price <= 0 or not (base or quote):
        return None
    quote_mint = p["mint_b"] if base_is_a else p["mint_a"]
    usd = {WSOL: sol_usd, USDC: 1.0, USDT: 1.0}.get(quote_mint)
    return {"address": p["address"], "dex": p["dex"], "base_mint": mint, "quote_mint": quote_mint,
            "quote_symbol": QUOTES.get(quote_mint), "price_quote": price,
            "price_usd": price * usd if usd else None, "base_amount": base, "quote_amount": quote,
            "quote_side_usd": quote * usd if usd else None,
            "liquidity_usd": (quote + base * price) * usd if usd else None}


def summarize(pools: list, sol_usd: float) -> dict:
    """Headline price: the median pool price, weighted by the SOL, USDC or USDT in each pool.

    Weighting by the quote side matters. Anyone can mint a token and claim a huge base-side value,
    but the SOL or USDC in a pool is real. The median ignores pools whose price has gone stale.
    """
    half, best = sum(p["quote_side_usd"] for p in pools) / 2, None
    for p in sorted(pools, key=lambda p: p["price_usd"]):
        best, half = p, half - p["quote_side_usd"]
        if half <= 0:
            break
    return {"price_usd": best and best["price_usd"], "price_sol": best and best["price_usd"] / sol_usd,
            "price_pool": best and best["address"],
            "liquidity_usd": sum(p["liquidity_usd"] for p in pools) if pools else None,
            "pools": sorted(pools, key=lambda p: -p["liquidity_usd"])}


def decode_curve(address: str, mint: str, b: bytes, sol_usd: float) -> dict | None:
    """A pump.fun coin that is still on its bonding curve, as a pool. None once the curve is complete."""
    if len(b) < 49 or b[:8] != CURVE_DISC or b[48]:
        return None
    vt, vq, rt, rq = struct.unpack_from("<4Q", b, 8)
    quote_mint = _key(b, 83) if len(b) >= 115 and any(b[83:115]) else WSOL
    if quote_mint not in QUOTES or not vt:
        return None
    dec, usd = (9, sol_usd) if quote_mint == WSOL else (6, 1.0)
    price, quote = vq / 10**dec / (vt / 1e6), rq / 10**dec
    # Only the quote in the curve can be withdrawn, so it is the whole liquidity figure.
    return {"address": address, "dex": "pumpfun-curve", "base_mint": mint, "quote_mint": quote_mint,
            "quote_symbol": QUOTES[quote_mint], "price_quote": price, "price_usd": price * usd,
            "base_amount": rt / 1e6, "quote_amount": quote, "quote_side_usd": quote * usd, "liquidity_usd": quote * usd}


def _name_symbol(b: bytes, o: int) -> dict:
    out = {}
    for field in ("name", "symbol"):
        n = struct.unpack_from("<I", b, o)[0]
        out[field] = b[o + 4:o + 4 + n].rstrip(b"\0").decode("utf-8", "replace").strip()
        o += 4 + n
    return out


def decode_names(mint: bytes, metaplex: bytes | None) -> dict:
    """Name and symbol from the Metaplex account, or from the Token-2022 metadata inside the mint."""
    if metaplex:
        return _name_symbol(metaplex, 65)
    o = 166  # Token-2022 extensions: u16 type, u16 length, data
    while o + 4 <= len(mint):
        kind, size = struct.unpack_from("<2H", mint, o)
        if kind == 19:  # TokenMetadata: update authority, mint, name, symbol, ...
            return _name_symbol(mint, o + 4 + 64)
        if kind == 0:
            break
        o += 4 + size
    return {"name": None, "symbol": None}


# ---------------------------------------------------------------- lookups

def _price_pools(rpc: Rpc, found: dict) -> list:
    """[(pool, priced)] for {address: (program, bytes)}."""
    pools = [decode_pool(program, addr, raw) for addr, (program, raw) in found.items()]
    need = {k for p in pools for k in (p["vault_a"], p["vault_b"], p["mint_a"], p["mint_b"])}
    acc = rpc.accounts(sorted(need))
    out = []
    for p in pools:
        if all(p[k] in acc for k in ("vault_a", "vault_b", "mint_a", "mint_b")):
            va, vb, ma, mb = (acc[p[k]][1] for k in ("vault_a", "vault_b", "mint_a", "mint_b"))
            out.append((p, price_pool(p, _u64(va, 64), _u64(vb, 64), ma[44], mb[44])))
    return out


def sol_price(rpc: Rpc) -> float:
    found = rpc.accounts([SOL_USD_POOL])
    if not found:
        raise RpcError("the SOL/USDC reference pool was not returned")
    return _price_pools(rpc, found)[0][1]["a_per_b"]


def find_pools(rpc: Rpc, mint: str) -> tuple:
    """({address: (program, bytes)}, [searches that failed])."""
    def search(job):
        dex, offset = job
        program, size, *_ = DEXES[dex]
        filters = [{"memcmp": {"offset": offset, "bytes": mint}}] + ([{"dataSize": size}] if size else [])
        params = [program, {"encoding": "base64", "commitment": "confirmed", "filters": filters}]
        try:
            rows = rpc.call("getProgramAccounts", params, retries=1 if dex == "pumpswap" else None)
            return {r["pubkey"]: (program, base64.b64decode(r["account"]["data"][0])) for r in rows}, None
        except RpcError as e:
            return {}, {"dex": dex, "error": str(e)}

    jobs = [(dex, off) for dex, spec in DEXES.items() for off in spec[2:]]
    found, failed = {}, []
    with ThreadPoolExecutor(4) as pool:
        for rows, err in pool.map(search, jobs):
            found.update(rows)
            if err and err not in failed:
                failed.append(err)
    # The canonical PumpSwap pool has a known address, so it is found even if that search is refused.
    found.update(rpc.accounts([pumpswap_pool_address(mint)]))
    ok = {}
    for addr, (program, raw) in found.items():
        try:
            p = decode_pool(program, addr, raw)
        except ValueError:
            continue
        if (p["mint_b"] if p["mint_a"] == mint else p["mint_a"]) in QUOTES:
            ok[addr] = (program, raw)
    return ok, failed


def get_token(rpc: Rpc, mint: str, min_liquidity_usd: float = 0.0) -> dict:
    if mint in QUOTES:
        raise ValueError(f"{QUOTES[mint]} is a quote token here; ask for the other side of the pair")
    meta_key = pda([b"metadata", b58decode(METAPLEX), b58decode(mint)], METAPLEX)
    curve_key = pda([b"bonding-curve", b58decode(mint)], PUMP)
    acc = rpc.accounts([mint, meta_key, curve_key])
    if mint not in acc or acc[mint][0] not in TOKEN_PROGRAMS or len(acc[mint][1]) < 82:
        raise NotFound(f"{mint} is not a token mint")
    raw = acc[mint][1]
    decimals = raw[44]
    sol_usd = sol_price(rpc)
    found, failed = find_pools(rpc, mint)
    pools = [v for v in (view(p, q, mint, sol_usd) for p, q in _price_pools(rpc, found)) if v]
    curve = curve_key in acc and decode_curve(curve_key, mint, acc[curve_key][1], sol_usd)
    if curve:
        pools.append(curve)
    out = summarize(pools, sol_usd)
    supply = _u64(raw, 36) / 10**decimals
    shown = [p for p in out.pop("pools") if p["liquidity_usd"] >= min_liquidity_usd]
    return {"mint": mint, **decode_names(raw, acc.get(meta_key, (None, None))[1]), "decimals": decimals,
            "supply": supply, **out, "fdv_usd": out["price_usd"] and out["price_usd"] * supply,
            "sol_usd": sol_usd, "pool_count": len(pools), "pools": shown, "incomplete": failed}


def get_pool(rpc: Rpc, address: str) -> dict:
    found = rpc.accounts([address])
    if not found:
        raise NotFound(f"{address} does not exist")
    try:
        priced = _price_pools(rpc, found)
    except ValueError as e:
        raise NotFound(str(e)) from None
    if not priced:
        raise NotFound(f"{address} has no token vaults")
    p, q = priced[0]
    # Quote in SOL, USDC or USDT where one side is one of them.
    base = p["mint_b"] if p["mint_a"] in QUOTES and p["mint_b"] not in (USDC, USDT) else p["mint_a"]
    out = view(p, q, base, sol_price(rpc))
    if not out:
        raise NotFound(f"{address} is empty")
    return out


if __name__ == "__main__":
    if len(sys.argv) != 2 or not is_pubkey(sys.argv[1]):
        sys.exit("usage: python3 solana_pools.py <MINT>")
    try:
        print(json.dumps(get_token(Rpc(), sys.argv[1], min_liquidity_usd=1000), indent=2))
    except (RpcError, NotFound, ValueError) as e:
        sys.exit(f"error: {e}")
