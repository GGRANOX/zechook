ZecHook: shielded Zcash payments for developers
Category: VI. Developer Tools & Infrastructure

An app creates an invoice over a small API and gets a ZIP-321 link + QR code with a fresh Orchard address for every invoice. ZecHook watches the wallet and sends signed, retried webhooks: paid, partially paid, expired, late.

Highlight: private refunds. The customer can put their own shielded refund address inside the encrypted memo; when a refund is due, the webhook carries a ready ZIP-321 refund request for the shop's wallet.

The gateway only reads the wallet (it can never spend). 50 tests, demo on real zcashd nodes (local regtest, test coins only).

GitHub: https://github.com/GGRANOX/zechook
