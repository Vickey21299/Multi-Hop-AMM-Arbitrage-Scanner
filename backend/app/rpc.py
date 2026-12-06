"""Minimal async JSON-RPC client with request batching and hand-rolled ABI helpers.

We only need a handful of view functions, so instead of pulling in web3.py we encode
calldata by hand (4-byte selector + 32-byte words) and decode the returned words.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx

log = logging.getLogger(__name__)

# 4-byte selectors = keccak256(signature)[:4]
SEL_GET_PAIR = "0xe6a43905"      # getPair(address,address)
SEL_GET_RESERVES = "0x0902f1ac"  # getReserves()
SEL_TOKEN0 = "0x0dfe1681"        # token0()
SEL_TOKEN1 = "0xd21220a7"        # token1()
SEL_SYMBOL = "0x95d89b41"        # symbol()
SEL_DECIMALS = "0x313ce567"      # decimals()

SEL_TRY_AGGREGATE = "0xbce38bd7"  # Multicall3.tryAggregate(bool,(address,bytes)[])

ZERO_ADDR = "0x" + "0" * 40


def _w(n: int) -> str:
    return format(n, "064x")


def encode_try_aggregate(calls: list[tuple[str, str]]) -> str:
    """ABI-encode tryAggregate(false, calls). Each element is a dynamic tuple (address, bytes)."""
    elems = []
    for to, data in calls:
        b = data.removeprefix("0x")
        nbytes = len(b) // 2
        padded = b.ljust(((nbytes + 31) // 32) * 64, "0")
        elems.append(enc_address(to) + _w(0x40) + _w(nbytes) + padded)
    head, offset = [], 32 * len(elems)  # offsets are relative to the start of the offsets area
    for e in elems:
        head.append(_w(offset))
        offset += len(e) // 2
    return SEL_TRY_AGGREGATE + _w(0) + _w(0x40) + _w(len(calls)) + "".join(head) + "".join(elems)


def decode_try_aggregate(hexdata: str) -> list[str | None]:
    """Decode (bool success, bytes returnData)[] -> hex string or None for failed sub-calls."""
    h = hexdata.removeprefix("0x")
    word = lambda pos: int(h[pos * 2: pos * 2 + 64], 16)  # pos in bytes
    arr = word(0)
    n = word(arr)
    base = arr + 32
    out: list[str | None] = []
    for i in range(n):
        el = base + word(base + 32 * i)
        ok = word(el)
        boff = el + word(el + 32)
        ln = word(boff)
        data = h[(boff + 32) * 2:(boff + 32 + ln) * 2]
        out.append("0x" + data if ok and ln else None)
    return out


def enc_address(addr: str) -> str:
    return addr.lower().removeprefix("0x").rjust(64, "0")


def words(hexdata: str) -> list[str]:
    h = (hexdata or "0x").removeprefix("0x")
    return [h[i:i + 64] for i in range(0, len(h), 64)]


def dec_uint(word: str) -> int:
    return int(word, 16) if word else 0


def dec_address(word: str) -> str:
    return "0x" + word[-40:] if word else ZERO_ADDR


def dec_string(hexdata: str) -> str:
    """Decode an ABI `string` return; also handles legacy bytes32 symbols (e.g. MKR)."""
    w = words(hexdata)
    if not w:
        return "?"
    try:
        if len(w) >= 3 and dec_uint(w[0]) == 32:  # dynamic string
            n = dec_uint(w[1])
            raw = bytes.fromhex("".join(w[2:]))[:n]
        else:  # bytes32
            raw = bytes.fromhex(w[0]).rstrip(b"\x00")
        return raw.decode("utf-8", errors="ignore") or "?"
    except Exception:  # noqa: BLE001
        return "?"


class RpcClient:
    def __init__(self, url: str, batch_size: int = 100, timeout: float = 30.0, max_concurrency: int = 4,
                 multicall_address: str | None = None, multicall_chunk: int = 300):
        self.url = url
        self.multicall_address = multicall_address
        self.multicall_chunk = multicall_chunk
        self.batch_size = batch_size
        self.timeout = timeout
        self.sem = asyncio.Semaphore(max_concurrency)
        self.requests_sent = 0

    async def _post(self, client: httpx.AsyncClient, payload: list[dict]) -> list[dict]:
        async with self.sem:
            for attempt in range(6):
                try:
                    r = await client.post(self.url, json=payload)
                    r.raise_for_status()
                    self.requests_sent += 1
                    data = r.json()
                    if isinstance(data, dict):  # some nodes answer a batch error as one object
                        raise RuntimeError(f"RPC error: {data}")
                    return data
                except Exception as e:  # noqa: BLE001
                    if attempt == 5:
                        raise
                    log.warning("RPC batch failed (%s), retrying", str(e)[:80])
                    await asyncio.sleep(1.0 * 2 ** attempt)
        return []

    async def batch_call(self, calls: list[tuple[str, str]], block: str = "latest") -> list[str | None]:
        """calls = [(to, calldata)] -> list of hex results (None on revert), same order."""
        payloads = [
            {"jsonrpc": "2.0", "id": i, "method": "eth_call", "params": [{"to": to, "data": data}, block]}
            for i, (to, data) in enumerate(calls)
        ]
        out: list[str | None] = [None] * len(calls)
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            chunks = [payloads[i:i + self.batch_size] for i in range(0, len(payloads), self.batch_size)]
            results = await asyncio.gather(*(self._post(client, c) for c in chunks))
        for res in results:
            for item in res:
                out[item["id"]] = item.get("result")
        return out

    async def call_many(self, calls: list[tuple[str, str]], block: str = "latest") -> list[str | None]:
        """Use Multicall3 if configured (hundreds of calls per eth_call), else plain batching."""
        if not self.multicall_address:
            return await self.batch_call(calls, block)
        chunks = [calls[i:i + self.multicall_chunk] for i in range(0, len(calls), self.multicall_chunk)]
        raw = await self.batch_call([(self.multicall_address, encode_try_aggregate(c)) for c in chunks], block)
        out: list[str | None] = []
        for c, r in zip(chunks, raw):
            out.extend(decode_try_aggregate(r) if r else [None] * len(c))
        return out

    async def block_number(self) -> int:
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            r = await client.post(self.url, json={"jsonrpc": "2.0", "id": 1, "method": "eth_blockNumber", "params": []})
            r.raise_for_status()
            return int(r.json()["result"], 16)
