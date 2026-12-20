# ZecHook: shielded Zcash payment notifications for developers

ZecHook lets any web app accept **shielded Zcash (Orchard) payments** the way it would accept card payments: the app asks for an invoice over a small HTTP API, the customer pays a standard **ZIP-321** payment request (link or QR code), and the app gets a **signed webhook** when the payment arrives and again when it is confirmed.

Every invoice gets **its own diversified Orchard address**, so payments for different invoices cannot be linked to each other or to the shop on chain. The gateway only **reads** the merchant wallet: its RPC client refuses every method that could spend money or export a key.

**Private refunds.** A shielded payment has no visible sender, so a shop normally cannot refund a late payment or an overpayment. ZecHook's payment page lets the customer add their own shielded address, which travels **inside the encrypted memo** of the payment, readable only by the shop's wallet. When a refund is due, the webhook carries a ready ZIP-321 refund request; the shop opens it in its wallet and the money goes back, shielded, with nobody else ever seeing who paid whom.

Test funds only: everything in this repository runs on a private Zcash **regtest** chain. No real money.

| | |
|---|---|
| Category | VI. Developer Tools & Infrastructure (payment link/QR generator + payment notification service) |
| Challenge | None |
| License | MIT |
| Network | Local Zcash regtest (real `zcashd` v6.20.0 nodes, NU6.1 rules, Orchard). Testnet: same RPC interface, see [Limitations](#7-project-limitations) |
| Demo video | [`demo-out/zechook-demo.mp4`](demo-out/zechook-demo.mp4) (2:50, rendered from the real demo run by `scripts/render_video.py`; narrated version in the Telegram Submissions post) |
| Submitted version | the full commit hash given in the buildz.cash submission form |

## 1. Team

- **Name:** Artyom (GitHub `GGRANOX`), solo
- **Role:** idea and product decisions, review, testing, demo

## 2. Project Description

**Problem.** A developer who wants to accept ZEC today has to run a wallet, generate addresses, poll RPC calls, match incoming notes to orders, count confirmations, handle underpayments, expiry and reorgs, and build payment links and QR codes by hand. Most give up or reuse one address for everyone, which links all customers together. Card and crypto processors solve this with "create invoice + webhook" APIs, but they are custodial or transparent.

**Who it is for.** Shops, donation pages, bots, SaaS products and hackathon projects that want to take shielded ZEC with a few lines of code, on their own node, without a custodian.

**How it works.**

```
 your app ──POST /v1/invoices──▶ ZecHook ──z_getaddressforaccount(new diversifier)──▶ merchant zcashd
    ▲                              │  ZIP-321 URI + QR + /pay/<id> page
    │                              ▼
    │                         customer wallet ──── shielded Orchard payment (memo: invoice id) ───▶ chain
    │                                                                                          │
    └──── signed webhook ◀── ZecHook watcher ◀── z_listreceivedbyaddress / z_viewtransaction ◀──┘
          invoice.paid        (status machine, confirmations, retries)
```

1. The app calls `POST /v1/invoices` with an amount, a description and its own metadata (for example an order id).
2. ZecHook derives a **fresh diversified Orchard Unified Address** for that invoice and returns a ZIP-321 URI (`zcash:<address>?amount=…&memo=…&message=…`), a QR code and a hosted payment page `/pay/<id>`.
3. The watcher reads the wallet every few seconds, matches each received output to its invoice by the exact receiving address (read with `z_viewtransaction`), and moves the invoice through `open → partially_paid → confirming → paid`, or to `expired`.
4. Every change becomes an event, delivered as an HTTP POST signed with HMAC-SHA256 (`ZecHook-Signature: t=…,v1=…`), retried with backoff until the app answers 2xx.

Webhook events:

| Event | When |
|---|---|
| `invoice.created` | invoice issued |
| `payment.detected` | a payment to the invoice address appears (often already in the mempool) |
| `invoice.partially_paid` | less than the amount arrived; payload says how much is missing |
| `invoice.confirming` | the full amount arrived, waiting for the required confirmations |
| `invoice.paid` | the full amount has the required confirmations; payload has `overpaid_zat` and txids |
| `invoice.expired` | the payment window closed before the full amount arrived; payload has `refund_zat` |
| `payment.late` | money arrived after expiry; payload has a `refund` request |
| `payment.reorged` | a payment that was seen is no longer in the chain |

Events that mean money must go back (`invoice.expired` with a partial payment, `invoice.paid` with an overpayment, `payment.late`) carry a `refund` object:

```json
"refund": {
  "reason": "late payment",
  "amount": "0.03",
  "address": "u1…customer's own shielded address, read from the encrypted memo…",
  "refund_uri": "zcash:u1…?amount=0.03&memo=UmVmdW5kIGZvciBpbnZf…"
}
```

If the customer left no refund address, `address` is `null` and the event says so, so the shop knows to ask the customer instead of guessing.

How the refund address gets there: on `/pay/<id>` the customer can open "Add a refund address", paste their own shielded address, and the page regenerates the QR code and wallet link. The ZIP-321 memo then reads:

```
ZecHook inv_…: Concert ticket
refund:u1…
```

Only shielded refund addresses on the shop's network are accepted (a transparent refund would undo the privacy), and the memo is cut to fit ZIP-321's 512-byte limit.

It also ships the organizers' starter idea as a CLI: `zechook uri build` / `zechook uri parse` generate and **strictly validate** ZIP-321 payment links (all spec rules and test vectors), and `zechook address` decodes any Zcash address, including the receivers inside a Unified Address.

## 3. Zcash Integration

- **How it uses Zcash.** Invoices are paid with shielded Orchard transactions. ZecHook uses unified-address diversification (ZIP 316) to give each invoice an unlinkable address from one wallet account, puts the invoice id in the encrypted memo, and reads received notes, memos and confirmations from the wallet.
- **Tools and protocols.**
  - `zcashd` v6.20.0 JSON-RPC: `z_getaddressforaccount` (with a diversifier index), `z_listreceivedbyaddress`, `z_viewtransaction`, `getblockcount`, `getblockchaininfo`.
  - ZIP 321 (payment request URIs), implemented from the spec in `zechook/zip321.py`, tested against the spec's own valid and invalid examples.
  - ZIP 316 (Unified Addresses): Bech32m and F4Jumble decoding in `zechook/encoding.py`, so ZecHook can check that an address has an Orchard receiver and belongs to the expected network. ZIP 320 TEX, Sapling (Bech32) and transparent (Base58Check) addresses are validated too; Sprout is rejected.
  - ZIP 302 memo text decoding.
- **What stays private.**
  - On chain: amounts, addresses and memos of every payment (Orchard). Our demo's chain view shows a payment transaction with 0 transparent inputs, 0 transparent outputs, 2 Orchard actions; only the network fee leaves the shielded pool.
  - Between customers: each invoice has a different diversified address, so two customers cannot tell they paid the same shop, and one customer's invoices cannot be linked together.
  - The customer's refund address: it travels inside the encrypted memo, so only the shop's wallet can read it, and the refund goes back to it as another shielded payment.
  - Webhook payloads never include the customer's free memo text; it stays in the merchant wallet and the invoice API (`GET /v1/invoices/<id>`). The only part of a memo that reaches webhooks is a validated refund address, when a refund is due.
- **Who can see what.**
  - The customer sees only their own invoice (the payment page is reachable only with the random 96-bit invoice id).
  - The merchant (wallet + API key holder) sees all invoices and payments.
  - Webhook receivers see invoice id, status, amounts, txids and the app's own metadata. They can verify that the message came from ZecHook with the shared secret.
  - ZecHook itself can derive receiving addresses and read the wallet, but cannot spend: the RPC client has an allowlist of read-only methods (`zechook/rpc.py`, tested in `tests/test_server.py`). For defence in depth, run the gateway against a dedicated receiving wallet.

### Security notes

- API keys are stored only as SHA-256 hashes; the key and webhook secret are printed once by `zechook init`. The CLI runs with umask 077, so the database (which holds the webhook secret) is readable only by its owner. Keep it out of version control (`.gitignore` covers `*.db`).
- Webhook signatures use HMAC-SHA256 over `"<timestamp>.<body>"`, constant-time comparison and a 5-minute timestamp tolerance (stops replays). Each event has a stable id so receivers can drop duplicates.
- Plain `http://` webhook URLs are refused except for localhost.
- The payment page escapes all user text and sends a strict Content-Security-Policy, `no-store`, `nosniff` and `no-referrer`.
- An address that already received money is never handed out again (protects against a reset database on an old wallet).
- Logs shorten addresses and never contain keys, memos or client IPs.

## 4. Installation

- **Prerequisites:** Linux or macOS, Python 3.10+, Docker (only for the local regtest chain).
- **Dependencies:** [`segno`](https://pypi.org/project/segno/) (QR codes). Everything else is the Python standard library. The regtest chain uses the official `electriccoinco/zcashd:v6.20.0` Docker image.
- **Installation steps:**

```bash
git clone https://github.com/GGRANOX/zechook && cd zechook
python3 -m venv .venv && . .venv/bin/activate
pip install -e .
```

## 5. Running the Project

- **Configuration:** the merchant node's RPC is given by environment variables `ZECHOOK_RPC_URL`, `ZECHOOK_RPC_USER`, `ZECHOOK_RPC_PASSWORD`. The API key and webhook secret are created by `zechook init`.

**Full demo on a private regtest chain (about 2 minutes):**

```bash
./scripts/regtest_up.sh          # 3 zcashd nodes: shop, customer, miner
python scripts/bootstrap.py      # Orchard accounts, customer gets 2 regtest ZEC
python scripts/demo.py           # runs scenarios A-F, writes demo-out/
```

The demo starts the gateway (`zechook serve`), the example shop (`examples/merchant_shop.py`), a second webhook receiver and a block producer, then:

- **A.** Latte, 0.125 ZEC: the customer wallet parses the ZIP-321 link and pays. Shop gets `invoice.paid` after 3 confirmations and marks the order "PAID - shipping".
- **B.** Hoodie, 0.2 ZEC: the customer sends 0.05 (`invoice.partially_paid`, "missing 0.15 ZEC"), then the rest (`invoice.paid`).
- **C.** A second webhook endpoint was down from the start; once it comes up, every missed event is delivered (4-5 attempts each).
- **D.** Concert ticket with a 60-second window: nobody pays, `invoice.expired`. The customer then adds a refund address on the payment page and pays late. `payment.late` arrives with a ready refund request, the shop's wallet pays it, and the customer's wallet receives 0.03 ZEC with the memo "Refund for inv_… (late payment)" at the address it chose.
- **E.** A forged `invoice.paid` (wrong secret) and a replayed one (old timestamp) are rejected by the shop with HTTP 401.
- **F.** Privacy checks: 3 invoices have 3 different addresses but one wallet balance; the payment transaction has no transparent parts; the gateway's RPC client refuses `z_sendmany`.

Results: `demo-out/demo-log.jsonl` (every step with txids and block heights), `gateway.log`, `shop.log`, `deliveries.txt`, `qr-latte.png`, `pay-page-latte.html`. The files in `demo-out/` of this repository are from the run shown in the video.

The video is rendered from those files with `python scripts/render_video.py` (needs Pillow and ffmpeg). Every line on screen is copied from the logs; waiting between blocks is shortened and the 60-second payment window is marked as sped up, while each line keeps its real `t+` timestamp from the run.

**Using it in your own app:**

```bash
export ZECHOOK_RPC_URL=http://127.0.0.1:8232 ZECHOOK_RPC_USER=... ZECHOOK_RPC_PASSWORD=...
zechook init --db shop.db                        # prints API key + webhook secret once
zechook webhook --db shop.db add https://example.com/zechook
zechook serve --db shop.db --port 8090 --confirmations 3

curl -s -X POST http://127.0.0.1:8090/v1/invoices \
  -H "Authorization: Bearer $ZECHOOK_API_KEY" -H "Content-Type: application/json" \
  -d '{"amount": "0.125", "description": "Latte", "ttl": 900, "metadata": {"order_id": "A-17"}}'
# -> {"id": "inv_…", "address": "u1…", "payment_uri": "zcash:u1…?amount=0.125&memo=…", "pay_url": "/pay/inv_…", ...}
```

Verifying a webhook in Python (see `examples/merchant_shop.py` for a full receiver):

```python
from zechook.webhooks import verify, SignatureError
event = verify(WEBHOOK_SECRET, request.headers["ZecHook-Signature"], raw_body)  # raises SignatureError
if event["type"] == "invoice.paid":
    ship(event["data"]["metadata"]["order_id"])
```

Other languages: compute `hex(HMAC_SHA256(secret, t + "." + raw_body))`, compare it in constant time with `v1`, and reject `t` older than 5 minutes.

**ZIP-321 and address tools (no node needed):**

```bash
zechook uri build uregtest1… --amount 0.125 --memo "Order 42" --message "Latte" --qr latte.png
zechook uri parse 'zcash:?address=tmEZhbWHTpdKMw5it8YDspUXSMGQyFwovpU&amount=1&amount.1=2&address.2=ztestsapling10yy2ex5dcqkclhc7z7yrnjq2z6feyjad56ptwlfgmy77dmaqqrl9gyhprdx59qgmsnyfska2kez'
# INVALID: parameters at index 1 have no address
zechook address uregtest1…   # {"kind": "unified", "network": "regtest", "receivers": ["orchard"], ...}
zechook verify --secret whsec_… --header 't=…,v1=…' --body-file body.json
zechook events --db shop.db  # every event and its delivery state
```

## 6. Testing

- **Steps:**

```bash
python -m unittest discover -s tests -t .
```

- **Expected result:** `Ran 50 tests … OK`. They cover:
  - ZIP 321: the spec's valid and invalid examples, amounts (8 decimals, 21M cap), base64url memos (no padding, max 512 bytes), memo to transparent address rejected, unknown `req-` params rejected, network check, multi-payment round trip.
  - Addresses: a real Orchard UA from `zcashd`, checksum typos, F4Jumble round trip, receiver parsing, wrong padding, transparent-only UA, Sprout rejection.
  - Invoice state machine: confirmations, underpay then top-up, overpay, expiry, late payment, paid-before-expiry, reorg (and a one-poll gap that is not a reorg), foreign payments ignored, address reuse protection, input validation.
  - Private refunds: memo format and 512-byte limit, refund address extraction, transparent and wrong-network refund addresses rejected, refund requests in `payment.late`, `invoice.paid` (overpayment) and `invoice.expired`, the `/pay/<id>/uri?refund=` endpoint.
  - Webhooks: signing, tampered body, wrong secret, replay, malformed header, retries with backoff and give-up, stable event ids.
  - HTTP API: auth, invoice creation, payment page with QR, HTML escaping, CSP header, status endpoint, bad input; read-only RPC allowlist.
- **End-to-end on real nodes:** `scripts/demo.py` (section 5). Expected: orders 1 and 2 end "PAID - shipping", order 3 "expired, late payment: refund 0.03 ZEC ready to pay", the customer receives the refund at its own address, forged and replayed webhooks get 401, all deliveries `delivered`.

## 7. Project Limitations

- **Testnet / mainnet not run yet.** Everything was verified on a private regtest chain of real `zcashd` nodes, because the build machine could not reach testnet servers or faucets. ZecHook only uses standard `zcashd` RPC, so pointing `ZECHOOK_RPC_*` at a testnet or mainnet node should work, but that is not verified.
- **zcashd only.** `zcashd` is being replaced by Zebra + Zallet. A backend for Zallet or a light client (watch-only with a UFVK, so the gateway holds no spending key at all) is the main next step. Today ZecHook prevents spending in software (RPC allowlist), not cryptographically.
- **Orchard only.** Invoices use Orchard-only Unified Addresses. Wallets that cannot pay Orchard cannot pay these invoices.
- **Payment detection** relies on the wallet: zcashd sometimes lists a payment while it is still in the mempool and sometimes only after it is mined.
- **Single process, SQLite.** No horizontal scaling, no admin UI, no refunds (ZecHook reports what to refund; sending money is left to the merchant).
- **Reorg handling** is covered by unit tests with a simulated node, not by a real reorg on chain. A payment counts as reorged only after it is missing from 3 polls in a row, because zcashd can drop a payment from its list for a moment while it is being mined.
- **The refund memo line (`refund:<address>`) is ZecHook's own convention, not a ZIP.** It needs the customer to add an address on the payment page; a wallet that edits or drops the memo loses it. A refund still has to be sent by the shop from its own wallet.
- **Regtest helper:** `scripts/miner.py` waits until no wallet operation is running before mining a block, to avoid a zcashd assertion when a block arrives while an Orchard transaction is being built. Testnet and mainnet do not need it.

## What existed before the event, and AI disclosure

- No ZecHook code existed before Zcash Build Weekend (19-20 December 2026). The regtest setup idea (zcashd nodes in Docker, NU upgrades active from block 1, a miner that avoids the wallet race) comes from Artyom's other Build Weekend project, Zcash Arena, built the same weekend.
- **During the event:** the private refund flow was added on Saturday evening after the base gateway worked.
- **AI-generated code:** most of the code, tests and this README were written with Claude (Anthropic) under Artyom's direction. Artyom chose the idea and scope, reviewed the design and ran and checked the demo.
- **Third-party components:** `segno` (BSD-3-Clause) for QR codes; `electriccoinco/zcashd` Docker image; algorithms implemented from the public specs ZIP 316, ZIP 320, ZIP 321, ZIP 302, BIP 173/350 (Bech32/Bech32m). No third-party code is copied into this repository.
