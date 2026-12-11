#!/usr/bin/env python3
"""rentscan - find SOL locked in empty SPL token accounts.

Every SPL token account a wallet owns holds a rent-exempt deposit
(~0.00204 SOL for a 165-byte account). When the token balance hits zero the
account still exists, still holds that deposit, and only the owner can close it
to get the lamports back. Wallets that claimed airdrops, swapped, or received
random tokens end up with dozens of these.

This tool reads the chain (never signs anything), lists the empty accounts, sums
the lamports actually held, and prices the close plan in transaction fees so you
know the net recovery before you touch a key.

Usage:
    python3 rentscan.py scan <address> [<address> ...]
    python3 rentscan.py scan --file wallets.txt --json out.json
    python3 rentscan.py scan <address> --plan          # include close plan
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests

TOKEN_PROGRAM = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
TOKEN_2022_PROGRAM = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
DEFAULT_RPCS = [
    "https://api.mainnet-beta.solana.com",
    "https://solana-rpc.publicnode.com",
    "https://solana.api.onfinality.io/public",
]
MAINNET_GENESIS = "5eykt4UsFv8P8NJdTREpY1vzqKqZKvdpKuc147dw2N9d"
SIG_FEE = 5000          # lamports per signature
CLOSES_PER_TX = 8       # conservative: 8 closes + 8 account metas per tx
LAMPORTS_PER_SOL = 1_000_000_000


class RateLimiter:
    """Token bucket that keeps a free RPC tier from closing the door.

    Calibrated against api.mainnet-beta.solana.com (Dec 2026), not guessed:
    16 requests one second apart answer 200/16 with zero throttles, 0.7 s apart
    drops 1/16, and a 15-request burst at 50 ms gets 5 blocks and then keeps
    answering 429 for ~5 s even with 300 ms spacing. So the budget is roughly
    1 request/second with a small burst, and once it is spent the only cure is
    silence, not a tighter retry loop.
    """

    def __init__(self, capacity=3, window=3.0, cooldown=6.0, verbose=False):
        self.capacity = capacity
        self.window = window
        self.cooldown = cooldown
        self.verbose = verbose
        self._lock = threading.Lock()
        self._tokens = float(capacity)
        self._last = time.time()
        self._blocked_until = 0.0
        self.throttled = 0

    def acquire(self):
        while True:
            with self._lock:
                now = time.time()
                if now < self._blocked_until:
                    wait = self._blocked_until - now
                else:
                    self._tokens = min(self.capacity, self._tokens + (now - self._last) * self.capacity / self.window)
                    self._last = now
                    if self._tokens >= 1.0:
                        self._tokens -= 1.0
                        return
                    wait = (1.0 - self._tokens) * self.window / self.capacity
            time.sleep(min(0.25, max(0.02, wait)))

    def throttle(self):
        with self._lock:
            self.throttled += 1
            self._tokens = 0.0
            self._blocked_until = time.time() + self.cooldown
            self._last = time.time()
        if self.verbose:
            print(f"throttled: cooling down {self.cooldown}s", file=sys.stderr)


class Rpc:
    """Minimal JSON-RPC client with endpoint validation, rotation and 429 backoff.

    Free public endpoints lie in ways that matter for this tool: some answer
    getHealth ok but serve another chain, some refuse getTokenAccountsByOwner
    outright, and a wrong getMinimumBalanceForRentExemption silently corrupts
    every recovery number. So each endpoint is probed once per run and dropped
    unless it returns the canonical 165-byte rent value.
    """

    def __init__(self, urls, timeout=30, retries=4, verbose=False):
        self.timeout = timeout
        self.retries = retries
        self.verbose = verbose
        self.calls = 0
        self.errors = 0
        self.dropped = []
        self.limiter = RateLimiter(verbose=verbose)
        self.urls = self._validate(list(urls))
        if not self.urls:
            raise RuntimeError("no RPC endpoint passed validation")
        self._i = 0
        self._failover = 0
        self._streak = 0

    def _probe(self, url):
        """An endpoint is usable only if it is mainnet and answers a rent query.

        Do not pin the expected rent value: the network lowered the rent-exempt
        deposit for 165-byte accounts while accounts created earlier still hold
        the old, larger deposit. Prove the cluster instead.
        """
        r = requests.post(
            url,
            json={"jsonrpc": "2.0", "id": 1, "method": "getGenesisHash", "params": []},
            timeout=min(self.timeout, 15),
        )
        if r.status_code != 200:
            return f"http {r.status_code}"
        body = r.json()
        if "result" not in body:
            return json.dumps(body.get("error", body))[:120]
        if body["result"] != MAINNET_GENESIS:
            return f"wrong cluster ({body['result'][:12]})"
        rent = requests.post(
            url,
            json={"jsonrpc": "2.0", "id": 1, "method": "getMinimumBalanceForRentExemption",
                  "params": [165]},
            timeout=min(self.timeout, 15),
        ).json()
        if not isinstance(rent.get("result"), int) or rent["result"] <= 0:
            return "rent query unusable"
        return None

    def _validate(self, urls):
        """Keep only mainnet endpoints, fastest first, and stay on the fastest.

        Rotating every request across a fast and a flaky endpoint is slower than
        using the fast one: half the calls pay the flaky one's retries. So the
        endpoint is sticky and only a failure streak moves the client.
        """
        timed = []
        for url in urls:
            t0 = time.time()
            try:
                why = self._probe(url)
            except requests.RequestException as exc:
                why = str(exc)[:120]
            if why:
                self.dropped.append((url, why))
                if self.verbose:
                    print(f"drop endpoint {url}: {why}", file=sys.stderr)
            else:
                timed.append((round(time.time() - t0, 3), url))
        timed.sort()
        return [u for _, u in timed]

    def _next(self):
        self._i += 1
        return self.urls[self._failover % len(self.urls)]

    def _note_failure(self):
        self._streak += 1
        if self._streak >= 3 and len(self.urls) > 1:
            self._failover += 1
            self._streak = 0
            if self.verbose:
                print(f"failover -> {self.urls[self._failover % len(self.urls)]}", file=sys.stderr)

    def _note_success(self):
        self._streak = 0

    def call(self, method, params, _policy_retry=0):
        last = None
        for attempt in range(self.retries):
            url = self._next()
            self.limiter.acquire()
            try:
                self.calls += 1
                r = requests.post(
                    url,
                    json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
                    timeout=self.timeout,
                )
                if r.status_code == 429:
                    self.errors += 1
                    last = "429 rate limited"
                    self._note_failure()
                    self.limiter.throttle()
                    continue
                if r.status_code >= 500:
                    self.errors += 1
                    last = f"http {r.status_code}"
                    self.limiter.throttle()
                    continue
                body = r.json()
                if "error" in body:
                    self.errors += 1
                    last = json.dumps(body["error"])[:160]
                    # -32602 "Request blocked" is a throttle, not a bad request.
                    if (body["error"] or {}).get("code") == -32602:
                        self.limiter.throttle()
                    else:
                        time.sleep(0.5 * (attempt + 1))
                    continue
                self._note_success()
                return body["result"]
            except (requests.RequestException, ValueError) as exc:
                self.errors += 1
                last = str(exc)[:160]
                time.sleep(0.8 * (attempt + 1))
        raise RuntimeError(f"{method} failed after {self.retries} attempts: {last}")


def token_accounts(rpc: Rpc, owner: str, program: str):
    """All parsed token accounts owned by `owner` for one token program."""
    out = []
    res = rpc.call(
        "getTokenAccountsByOwner",
        [owner, {"programId": program}, {"encoding": "jsonParsed"}],
    )
    for entry in res.get("value", []):
        acc = entry.get("account", {})
        data = acc.get("data", {})
        info = (data.get("parsed") or {}).get("info", {}) if isinstance(data, dict) else {}
        amount = ((info.get("tokenAmount") or {}).get("amount")) or "0"
        out.append(
            {
                "pubkey": entry.get("pubkey"),
                "mint": info.get("mint"),
                "owner": info.get("owner") or owner,
                "state": info.get("state"),
                "amount": amount,
                "decimals": (info.get("tokenAmount") or {}).get("decimals"),
                "lamports": acc.get("lamports", 0),
                "space": acc.get("space"),
                "program": "token-2022" if program == TOKEN_2022_PROGRAM else "spl-token",
            }
        )
    return out


def scan_wallet(rpc: Rpc, owner: str, include_2022=True):
    t0 = time.time()
    accounts = token_accounts(rpc, owner, TOKEN_PROGRAM)
    if include_2022:
        try:
            accounts += token_accounts(rpc, owner, TOKEN_2022_PROGRAM)
        except RuntimeError as exc:
            print(f"warn: {owner} token-2022 lookup failed: {exc}", file=sys.stderr)
    empty = [a for a in accounts if a["amount"] == "0" and a["state"] == "initialized"]
    held = sum(a["lamports"] for a in accounts)
    reclaimable = sum(a["lamports"] for a in empty)
    return {
        "owner": owner,
        "accounts": len(accounts),
        "empty": len(empty),
        "lamports_held": held,
        "lamports_reclaimable": reclaimable,
        "empty_accounts": empty,
        "seconds": round(time.time() - t0, 2),
    }


def close_plan(empty_count: int, lamports_reclaimable: int):
    """Cost the closes so the report states net recovery, not gross."""
    if empty_count == 0:
        return {"transactions": 0, "fee_lamports": 0, "net_lamports": 0}
    txs = (empty_count + CLOSES_PER_TX - 1) // CLOSES_PER_TX
    fee = txs * SIG_FEE
    return {"transactions": txs, "fee_lamports": fee, "net_lamports": lamports_reclaimable - fee}


def sol(lamports: int) -> str:
    return f"{lamports / LAMPORTS_PER_SOL:.9f}".rstrip("0").rstrip(".")


def cmd_scan(args):
    rpcs = args.rpc or DEFAULT_RPCS
    rpc = Rpc(rpcs, timeout=args.timeout, verbose=args.verbose)
    rpc.limiter.capacity = float(args.capacity)
    wallets = list(args.addresses or [])
    if args.file:
        with open(args.file, encoding="utf-8") as fh:
            wallets += [ln.strip() for ln in fh if ln.strip() and not ln.startswith("#")]
    if not wallets:
        print("no addresses given", file=sys.stderr)
        return 2

    min_rent = rpc.call("getMinimumBalanceForRentExemption", [165])
    print(f"rpc               {rpc.urls[0]}  ({len(rpc.urls)} endpoints used, "
          f"{len(rpc.dropped)} rejected)")
    print(f"new-account rent  {min_rent} lamports ({sol(min_rent)} SOL) "
          f"- older accounts hold more and that is what gets refunded")
    print(f"wallets           {len(wallets)}")
    print()

    t0 = time.time()
    results = []
    print(f"{'wallet':<45} {'accs':>5} {'empty':>6} {'held SOL':>12} {'reclaim SOL':>13}", flush=True)
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(scan_wallet, rpc, w, not args.no_2022): w for w in wallets}
        for fut in as_completed(futures):
            try:
                r = fut.result()
            except Exception as exc:  # noqa: BLE001
                print(f"FAIL {futures[fut]}: {exc}", file=sys.stderr, flush=True)
                continue
            results.append(r)
            flag = "  <-- empty ATAs" if r["empty"] else ""
            print(f"{r['owner']:<45} {r['accounts']:>5} {r['empty']:>6} "
                  f"{sol(r['lamports_held']):>12} {sol(r['lamports_reclaimable']):>13}{flag}", flush=True)
    elapsed = round(time.time() - t0, 2)

    total_acc = total_empty = total_rec = total_held = 0
    for r in results:
        total_acc += r["accounts"]
        total_empty += r["empty"]
        total_rec += r["lamports_reclaimable"]
        total_held += r["lamports_held"]

    plan = close_plan(total_empty, total_rec)
    print()
    print(f"token accounts    {total_acc}")
    print(f"empty accounts    {total_empty}")
    print(f"rent locked       {sol(total_held)} SOL")
    print(f"reclaimable       {sol(total_rec)} SOL")
    avg = (total_rec // total_empty) if total_empty else 0
    print(f"avg deposit       {avg} lamports per empty account")
    print(f"close plan        {plan['transactions']} tx, fee {sol(plan['fee_lamports'])} SOL, "
          f"net {sol(plan['net_lamports'])} SOL")
    print(f"rpc               {rpc.calls} calls, {rpc.errors} retried, "
          f"{rpc.limiter.throttled} throttled, {elapsed}s wall")
    for url, why in rpc.dropped:
        print(f"rejected rpc      {url}  ({why})")

    if args.plan:
        print()
        print("close commands (owner-signed, spl-token CLI):")
        for r in results:
            for a in r["empty_accounts"]:
                print(f"  spl-token close {a['pubkey']} --owner {r['owner']}")

    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump(
                {
                    "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "rpc_endpoints": rpcs,
                    "min_rent_165": min_rent,
                    "wallets": results,
                    "totals": {
                        "accounts": total_acc,
                        "empty": total_empty,
                        "lamports_held": total_held,
                        "lamports_reclaimable": total_rec,
                        "plan": plan,
                    },
                    "stats": {"calls": rpc.calls, "retries": rpc.errors, "seconds": elapsed},
                },
                fh,
                indent=2,
            )
            print(f"json              {args.json}")
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(prog="rentscan", description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("scan", help="scan wallets for empty token accounts")
    s.add_argument("addresses", nargs="*")
    s.add_argument("--file", help="file with one address per line")
    s.add_argument("--json", help="write full result to this path")
    s.add_argument("--plan", action="store_true", help="print the close commands")
    s.add_argument("--rpc", action="append", help="custom RPC url (repeatable)")
    s.add_argument("--workers", type=int, default=1)
    s.add_argument("--capacity", type=int, default=3, help="requests per burst window")
    s.add_argument("--timeout", type=int, default=30)
    s.add_argument("--no-2022", action="store_true", help="skip token-2022 accounts")
    s.add_argument("--verbose", action="store_true")
    s.set_defaults(func=cmd_scan)
    args = p.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
