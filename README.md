# rentscan

Find the SOL that is still locked inside empty SPL token accounts, and price the
close plan before you touch a key.

Every token account a wallet opens holds a rent-exempt deposit. When the token
balance reaches zero the account is still there, still holding that deposit, and
only the owner can close it to get the lamports back. Wallets that claimed
airdrops, swapped, or received random tokens end up with dozens or hundreds of
these accounts. Nothing in a normal wallet UI shows them as recoverable.

`rentscan` reads the chain. It never signs, never sends, never touches a private
key. It answers one question: how much SOL is sitting in empty token accounts
across these wallets, and what does it cost to get it back.

![race update video](video/winter-race-update-01.mp4)

## Why it exists

I keep a fleet of Solana wallets for testing and for client work. One audit
question kept coming up: how much of that SOL is parked in accounts I forgot
about? Existing tools either want a full wallet connection or show one wallet at
a time. I wanted a CLI that takes a list of public addresses and returns a number
I can act on, with the fee cost already subtracted.

## What it measures (real run, 11 Dec 2026)

```
$ python3 rentscan.py scan --file demo-wallets.txt
rpc               https://api.mainnet-beta.solana.com  (2 endpoints used, 1 rejected)
new-account rent  754475 lamports (0.000754475 SOL) - older accounts hold more and that is what gets refunded
wallets           13

wallet                                         accs  empty     held SOL   reclaim SOL
9WzDXwBbmkg8ZTbNMqUxvQRAyrZzDsGYdLVL9zYtAWWM   3211     58  6.528334364   0.129051317  <-- empty ATAs
2UCypCHnasHCKq56kraRTr61PSzBAAZzr9N51MHWkBww      0      0            0             0
...

token accounts    3211
empty accounts    58
rent locked       6.528334364 SOL
reclaimable       0.129051317 SOL
avg deposit       2225022 lamports per empty account
close plan        8 tx, fee 0.00004 SOL, net 0.129011317 SOL
rpc               28 calls, 1 retried, 1 throttled, 28.13s wall
```

The control wallet in that run is a public, high-activity address. Twelve of my
own fresh wallets returned zero accounts, which is a real answer: a negative
result is only trustworthy next to a positive control that proves the tool sees
accounts when they exist.

## The part that took the work: a free RPC is a shared budget

Measured against `api.mainnet-beta.solana.com`, not guessed:

| Test | Result |
|---|---|
| 15 requests, 50 ms apart | 5 x HTTP 429, then every request blocked |
| after the burst, 300 ms spacing | still 429, block lifts after ~5 s of silence |
| 16 requests, 1.0 s apart | 0 throttles |
| 16 requests, 0.7 s apart | first failures appear |

Three bugs came out of that measurement:

1. **Parallelism made it slower.** Six worker threads spent most of their time
   inside a cooldown, so a 13-wallet scan took 252 s. Sequential with a token
   bucket is under 30 s.
2. **Endpoint rotation made it slower too.** Rotating between a fast endpoint and
   a flaky one means half the calls pay the flaky one's retries. The client is
   now sticky on the fastest validated endpoint and only fails over after a
   three-failure streak.
3. **The rent constant is not a constant.** `getMinimumBalanceForRentExemption(165)`
   answers 754475 lamports today, while token accounts created earlier still hold
   2039280 and that larger deposit is what a close refunds. Any tool that
   hardcodes the old value under-reports recovery by roughly 2.7x. This tool sums
   the `lamports` field of each account instead.

The endpoint validator checks `getGenesisHash` against the mainnet genesis hash
before trusting an endpoint, because free endpoints happily answer 200 on the
wrong cluster.

## Usage

```bash
python3 rentscan.py scan <address> [<address> ...]
python3 rentscan.py scan --file wallets.txt --json out.json --plan
```

| flag | meaning |
|---|---|
| `--file` | one address per line, `#` comments allowed |
| `--json` | write the full per-account result |
| `--plan` | print the `spl-token close` command per empty account |
| `--rpc` | your own endpoint (repeatable); a paid RPC removes the pacing limit |
| `--capacity` | burst size for the token bucket |
| `--workers` | concurrency, default 1 on purpose |
| `--no-2022` | skip Token-2022 accounts |

Requirements: Python 3.9+ and `requests`. No wallet, no keypair, no signature.

## Closing the accounts

`rentscan` stops at the plan. Closing requires a signature from the account
owner, so the last step is yours:

```bash
spl-token close <token-account> --owner <wallet-keypair>
```

Batch 6 to 8 closes per transaction to keep the fee at 5000 lamports per
signature, and leave a little SOL in the wallet to pay it.

## Limits, stated plainly

- `getTokenAccountsByOwner` takes one owner per call, so the wall-clock cost is
  one request per wallet per token program. There is no batching across owners.
- Only Token and Token-2022 accounts are counted. Native SOL and stake accounts
  are out of scope.
- An account with a non-zero balance is never listed, even if the amount is
  dust; closing it would burn the balance.
- The reclaimable total is gross of fees until the close plan subtracts them, and
  the plan assumes 8 closes per transaction, which is conservative.
- Free-tier public RPC only. Point `--rpc` at a paid endpoint for large fleets.

## Built during

Superteam Vietnam **Build Station: Winter Challenge**, week 2 (Dec 2026).

## License

MIT
