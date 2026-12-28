"""Offline tests: python3 -m unittest discover -s tests

fixtures.json holds real mainnet accounts, one pool per DEX, all read at about the same time.
"""
import base64
import json
import sys
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import server
import solana_pools as sp

FX = json.loads((Path(__file__).parent / "fixtures.json").read_text())
BONK, COIN, CURVE_COIN = FX["bonk"], FX["coin"], FX["curve_coin"]


class FakeRpc(sp.Rpc):
    """Answers from the fixtures, the way a node would."""

    def __init__(self, broken=()):
        super().__init__("http://unused.invalid")
        self.broken = broken

    def call(self, method, params, retries=None):
        if method == "getMultipleAccounts":
            rows = [FX["accounts"].get(k) for k in params[0]]
            return {"value": [r and {"owner": r[0], "data": [r[1], "base64"]} for r in rows]}
        assert method == "getProgramAccounts"
        if params[0] in self.broken:
            raise sp.RpcError("getProgramAccounts: HTTP 429")
        out = []
        for key, (owner, data) in FX["accounts"].items():
            raw = base64.b64decode(data)
            ok = owner == params[0] and all(
                len(raw) == f["dataSize"] if "dataSize" in f else
                raw[f["memcmp"]["offset"]:][:32] == sp.b58decode(f["memcmp"]["bytes"]) for f in params[1]["filters"])
            if ok:
                out.append({"pubkey": key, "account": {"data": [data, "base64"]}})
        return out


class Pools(unittest.TestCase):
    def test_every_dex_agrees_on_the_price(self):
        prices = {dex: sp.get_pool(FakeRpc(), addr)["price_usd"] for dex, addr in FX["pools"].items() if dex != "pumpswap"}
        self.assertEqual(set(prices), set(sp.DEXES) - {"pumpswap"})
        for dex, p in prices.items():
            self.assertAlmostEqual(p / prices["orca-whirlpool"], 1, delta=0.03, msg=dex)

    def test_token(self):
        t = sp.get_token(FakeRpc(), BONK)
        self.assertEqual((t["symbol"], t["decimals"], t["pool_count"]), ("Bonk", 5, 5))
        self.assertAlmostEqual(t["fdv_usd"], t["price_usd"] * t["supply"])
        self.assertAlmostEqual(t["price_sol"] * t["sol_usd"], t["price_usd"])
        self.assertEqual(t["pools"], sorted(t["pools"], key=lambda p: -p["liquidity_usd"]))

    def test_pumpswap_pool_is_found_when_the_search_is_refused(self):
        t = sp.get_token(FakeRpc(broken=[sp.PUMPSWAP]), COIN)
        self.assertEqual([p["dex"] for p in t["pools"]], ["pumpswap"])
        self.assertEqual(t["incomplete"], [{"dex": "pumpswap", "error": "getProgramAccounts: HTTP 429"}])

    def test_coin_still_on_its_curve(self):
        t = sp.get_token(FakeRpc(), CURVE_COIN)
        self.assertEqual([p["dex"] for p in t["pools"]], ["pumpfun-curve"])
        self.assertGreater(t["price_usd"], 0)
        self.assertTrue(t["name"])  # stored in the Token-2022 mint

    def test_not_a_mint_and_not_a_pool(self):
        with self.assertRaises(sp.NotFound):
            sp.get_token(FakeRpc(), FX["pools"]["pumpswap"])
        with self.assertRaises(sp.NotFound):
            sp.get_pool(FakeRpc(), BONK)

    def test_fake_liquidity_does_not_move_the_price(self):
        real = {"price_usd": 1.0, "quote_side_usd": 5000.0, "liquidity_usd": 10000.0, "address": "real"}
        fake = {"price_usd": 900.0, "quote_side_usd": 1.0, "liquidity_usd": 9e12, "address": "fake"}
        self.assertEqual(sp.summarize([fake, real], 100.0)["price_usd"], 1.0)
        self.assertIsNone(sp.summarize([], 100.0)["price_usd"])


class Keys(unittest.TestCase):
    def test_key_goes_only_to_nolimitnodes(self):
        with mock.patch.dict("os.environ", {"NLN_API_KEY": "k"}, clear=True):
            self.assertEqual((sp.Rpc().url, sp.Rpc().headers["x-api-key"]), (sp.NLN_RPC, "k"))
            self.assertNotIn("x-api-key", sp.Rpc("https://example.com").headers)
        with mock.patch.dict("os.environ", {"NLN_API_KEY": "k", "SOLANA_RPC_URL": "https://example.com"}, clear=True):
            self.assertNotIn("x-api-key", sp.Rpc().headers)
        with mock.patch.dict("os.environ", {}, clear=True):
            self.assertEqual(sp.Rpc().url, sp.PUBLIC_RPC)

    def test_pubkeys(self):
        self.assertTrue(sp.is_pubkey(BONK))
        for bad in ("", "abc", "0" * 44, BONK + "1"):
            self.assertFalse(sp.is_pubkey(bad))


class Http(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = server.make_server("127.0.0.1", 0, FakeRpc())
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def get(self, path):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{self.srv.server_port}{path}", timeout=10) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)

    def test_routes(self):
        self.assertEqual(self.get("/health"), (200, {"status": "ok"}))
        self.assertEqual(self.get(f"/tokens/{BONK}?min_liquidity_usd=0&limit=2")[1]["pools"].__len__(), 2)
        self.assertEqual(self.get(f"/pools/{FX['pools']['meteora-dlmm']}")[1]["dex"], "meteora-dlmm")

    def test_errors(self):
        self.assertEqual(self.get("/nope")[0], 404)
        self.assertEqual(self.get("/tokens/abc")[0], 400)
        self.assertEqual(self.get(f"/tokens/{sp.USDC}")[0], 400)
        self.assertEqual(self.get(f"/pools/{BONK}")[0], 404)
        self.assertEqual(self.get(f"/tokens/{BONK}?limit=-1")[0], 400)

    def test_openapi_lists_every_route_and_field(self):
        spec = self.get("/openapi.json")[1]
        self.assertEqual(set(spec["paths"]), {"/tokens/{mint}", "/pools/{address}", "/health"})
        token, schemas = self.get(f"/tokens/{BONK}?min_liquidity_usd=0")[1], spec["components"]["schemas"]
        self.assertEqual(set(schemas["Token"]["properties"]), set(token))
        self.assertEqual(set(schemas["Pool"]["properties"]), set(token["pools"][0]))


if __name__ == "__main__":
    unittest.main()
