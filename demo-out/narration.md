# ZecHook demo: narration script (English, for the 2:50 video)

Read over `demo-out/zechook-demo.mp4`. Times are where each part starts on screen. About 2.3 words per second fits comfortably.

| Time | Screen | Narration |
|---|---|---|
| 0:00 | Title card | Hi, I'm Artyom. This is ZecHook: a tool that lets any app accept shielded Zcash payments with an invoice API and signed webhooks. |
| 0:07 | Setup | Everything you see is a real run on a local regtest chain of three zcashd nodes: a shop, a customer and a miner. The shop runs ZecHook next to its own wallet and registers two webhook endpoints. The second one is down on purpose. |
| 0:16 | A. Latte | A customer orders a latte. ZecHook creates an invoice with a brand-new Orchard address, used for this invoice only, and gives a ZIP-321 link and QR code. The customer's wallet reads the link, sends a shielded payment, and ZecHook counts confirmations block by block. After three confirmations the shop receives a signed invoice-paid webhook and ships the order. |
| 0:46 | B. Hoodie | Next, a hoodie for 0.2 ZEC. The customer sends only 0.05. The shop gets a partially-paid webhook that says exactly what is missing. The customer tops up, the two payments add up, and the invoice is paid. |
| 1:10 | C. Retries | Remember the endpoint that was down? ZecHook kept retrying with backoff, and as soon as it came back, every missed event was delivered. |
| 1:24 | D. Private refund | Now my favourite part. A concert ticket with a sixty-second payment window. Nobody pays, so it expires. Then the customer pays anyway. On a shielded payment there is no visible sender, so how do you refund? On the payment page the customer adds their own shielded address, and it travels inside the encrypted memo, so only the shop can read it. The late-payment webhook comes with a ready ZIP-321 refund request, the shop's wallet pays it, and the customer gets the money back at their own address. Nobody else saw any of it. |
| 2:08 | E. Attacks | Next, an attacker forges an invoice-paid webhook, then replays an old one. Both are rejected, because every webhook is signed with HMAC and has a timestamp window. |
| 2:22 | F. Privacy | Finally, privacy. Three invoices got three unlinkable addresses, all in one wallet. On chain the payment has no address, no amount and no memo, only the fee. And ZecHook can read the wallet but never spend: its RPC client blocks every sending method. |
| 2:42 | End card | Fifty unit tests pass. ZecHook is open source under MIT, built during the Build Weekend with help from Claude. Thanks for watching! |

Mixing your recording into the video (replace `voice.m4a` with your file):

```bash
ffmpeg -i demo-out/zechook-demo.mp4 -i voice.m4a -map 0:v -map 1:a -c:v copy -c:a aac -b:a 96k -shortest zechook-demo-voice.mp4
```
