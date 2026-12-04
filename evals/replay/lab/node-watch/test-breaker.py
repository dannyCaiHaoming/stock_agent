"""不联网：monkeypatch 验证 SEC 熔断。运行：.venv/bin/python -I .local/runs/node-watch/test-breaker.py"""
import http.client, importlib.util, sys, time, tempfile, pathlib
sys.argv = ["x"]
spec = importlib.util.spec_from_file_location("fn", "scripts/forward-nodes.py"); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
time.sleep_real = time.sleep
slept = []
time.sleep = lambda s: slept.append(s)       # 不真等
tmp = pathlib.Path(tempfile.mkdtemp())
m.V2 = True; m.NODES = tmp / "n.jsonl"; m.START_MARKET = m.START_STOCK = "2026-12-01"
m.BENCH_V2.update({"AAA": "XLK", "BBB": "XLK", "CCC": "XLK", "DDD": "XLK", "EEE": "XLK", "FFF": "XLK", "GGG": "XLK", "HHH": "XLK",
                   "III": "XLK", "JJJ": "XLK"})
real_px = m.px
spy = real_px("SPY")
fake = {"d": spy["d"], "o": spy["o"], "h": spy["h"], "l": spy["l"], "c": spy["c"], "ix": spy["ix"]}
m.PX.update({t: fake for t in m.BENCH_V2})
m.universe = lambda: list(m.BENCH_V2)
calls = []
def boom(t, **kw):
    calls.append(t); raise http.client.IncompleteRead(b"x")
m.data_tools.list_filings = boom
n = m.scan("2026-12-01", None)
nodes = [__import__("json").loads(l) for l in m.NODES.open()]
dm = [x for x in nodes if x["type"] == "data_missing"]
print("list_filings 被调用的股票:", calls)
print("data_missing 原因:", [(x["ticker"], x["detail"]["what"], x["detail"]["error"][:30]) for x in dm])
assert len(set(calls)) == 8 and len(calls) == 16, calls                       # 连续 8 次后熔断，不再请求
assert m.SEC_BREAKER["open_at"]
assert [x["detail"]["error"] for x in dm].count("sec_circuit_open") == 2   # 后 2 只
assert all(x["detail"]["what"] == "filings" for x in dm)                 # 价格路径不受影响：没有 price 类 data_missing
assert 30 in slept and 5 not in slept                                     # IncompleteRead 只重试 1 次，间隔 30 秒
print("OK: 熔断后剩余记 sec_circuit_open，价格路径正常，断连类只重试 1 次（间隔 30s）")
