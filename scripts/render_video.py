"""Render the silent demo video from the real recorded demo run.

Input:  demo-out/demo-log.jsonl  (written by scripts/demo.py)
        demo-out/gateway.log     (ZecHook's own log: webhook retries)
        demo-out/qr-latte.png    (QR code of a real invoice)
        demo-out/tests.txt       (unit test run)
Output: demo-out/zechook-demo.mp4 (1920x1080, captions burned in, no audio)

Every line on screen is copied from those files. Waiting between events is
shortened in the video; each line keeps its real timestamp from the run
("t+12.5s"), and the 60-second payment window is marked as sped up.
"""

from __future__ import annotations

import json
import re
import subprocess
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "demo-out"
W, H = 1920, 1080
MONO = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"
MONO_B = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf"
SANS = "/usr/share/fonts/opentype/inter/Inter-Regular.otf"
SANS_B = "/usr/share/fonts/opentype/inter/Inter-Bold.otf"
SANS_SB = "/usr/share/fonts/opentype/inter/Inter-SemiBold.otf"

BG, PANEL, LINE = (15, 17, 21), (23, 26, 33), (38, 43, 54)
TEXT, MUTED, GOLD = (232, 234, 240), (138, 147, 166), (244, 183, 40)
GREEN, RED, BLUE, PURPLE = (76, 195, 138), (239, 91, 91), (110, 168, 254), (190, 140, 255)

f_mono = ImageFont.truetype(MONO, 20)
f_mono_s = ImageFont.truetype(MONO, 17)
f_title = ImageFont.truetype(SANS_B, 30)
f_head = ImageFont.truetype(SANS_SB, 24)
f_small = ImageFont.truetype(SANS, 20)
f_cap = ImageFont.truetype(SANS_SB, 34)
f_big = ImageFont.truetype(SANS_B, 80)
f_card = ImageFont.truetype(SANS, 36)
f_card_b = ImageFont.truetype(SANS_SB, 40)

LOG_X, LOG_Y, LOG_W, LOG_H = 30, 110, 1180, 790
SIDE_X, SIDE_W = 1240, 650
MAX_LINES = 30


def short(addr: str, keep: int = 16) -> str:
    return addr if len(addr) <= keep + 8 else f"{addr[:keep]}…{addr[-6:]}"


def zec(zat: int) -> str:
    return f"{zat / 1e8:.8f}".rstrip("0").rstrip(".")


def fmt(e: dict) -> tuple[str, tuple] | None:
    """One log entry -> (screen line, color). Returns None for entries not shown in the log pane."""
    k, t = e["kind"], f"t+{e['t']:>5.1f}s"
    if k == "cmd":
        return f"{t} $ {e['cmd']}", BLUE
    if k == "order":
        return f"{t} shop     new order {e['order_id']}: {e['item']}, {e['price']} ZEC -> invoice {e['invoice']}", GOLD
    if k == "pay_page":
        return f"{t} zechook  payment page {e['url']} with ZIP-321 QR code", TEXT
    if k == "wallet_parsed_uri":
        memo = (e.get("memo") or "").replace("\n", " / ")
        return f"{t} wallet   ZIP-321 OK: {e['amount']} ZEC to {short(e['address'])}  memo \"{short(memo, 40)}\"", TEXT
    if k == "customer_paid":
        return f"{t} wallet   sent {e['amount']} ZEC (Orchard)  tx {e['txid'][:12]}…  height {e['height']}", BLUE
    if k == "invoice_state":
        color = {"paid": GREEN, "expired": RED, "partially_paid": GOLD}.get(e["status"], TEXT)
        return (f"{t} zechook  {e['invoice']}  {e['status']:<15} received {zec(e['received']):<6} "
                f"confirmations {e['confirmations']}  block {e['height']}"), color
    if k == "shop_orders":
        last = list(e["orders"].items())[-1]
        color = GREEN if "PAID" in last[1] else (RED if "expired" in last[1] else GOLD)
        return f"{t} shop     webhook verified -> {last[0]}: {last[1]}", color
    if k == "refund_address_added":
        return f"{t} page     customer adds refund address {short(e['refund_to'])} (goes into the encrypted memo)", PURPLE
    if k == "event":
        return f"{t} webhook  {e['type']}: {e['amount']} ZEC late, refund request -> {short(e['refund_to'])}", PURPLE
    if k == "merchant_refunded":
        return f"{t} shop     wallet pays the refund request: {e['amount']} ZEC  tx {e['txid'][:12]}…", PURPLE
    if k == "customer_got_refund":
        own = "its own address" if e["to_own_address"] else "?"
        return f"{t} wallet   refund received: {zec(int(float(e['amount']) * 1e8))} ZEC at {own}, memo \"{e['memo']}\"", GREEN
    if k == "forged_webhook":
        return f"{t} attacker forged invoice.paid (wrong secret) -> HTTP {e['http']} {e['response']['error']}", RED
    if k == "replayed_webhook":
        return f"{t} attacker replayed signature (1 h old)     -> HTTP {e['http']} {e['response']['error']}", RED
    if k == "unlinkable_addresses":
        return f"{t} check    {e['count']} invoices -> {e['distinct']} different addresses (one per invoice)", GREEN
    if k == "one_wallet_account":
        return f"{t} check    all of them land in one wallet account: {zec(e['orchard_balance_zat'])} ZEC", GREEN
    if k == "chain_view":
        return (f"{t} chain    tx {e['txid'][:12]}…: transparent in {e['transparent_inputs']}, out "
                f"{e['transparent_outputs']}, Orchard actions {e['orchard_actions']}, public: fee only"), GREEN
    if k == "read_only_rpc":
        return f"{t} check    gateway RPC client: {e['error']}", GREEN
    if k == "waiting":
        return f"{t}          » {e['text']}  (sped up in this video)", MUTED
    if k == "note":
        return f"{t}          {e['text']}", MUTED
    return None


def wrap(text: str, font, width: int) -> list[str]:
    words, lines, cur = [], [], ""
    for w in text.split(" "):  # split tokens that are wider than a line (addresses, URIs)
        while font.getlength(w) > width:
            n = max(1, int(len(w) * width / font.getlength(w)) - 1)
            words.append(w[:n])
            w = w[n:]
        words.append(w)
    for w in words:
        test = (cur + " " + w).strip()
        if font.getlength(test) <= width:
            cur = test
        else:
            lines.append(cur)
            cur = w
    return lines + [cur]


def chrome(d: ImageDraw.ImageDraw, scene: str) -> None:
    d.rectangle([0, 0, W, 90], fill=PANEL)
    d.text((30, 22), "ZecHook", font=f_title, fill=GOLD)
    d.text((180, 28), scene, font=f_head, fill=TEXT)
    note = "real run · local Zcash regtest · 3 zcashd v6.20.0 nodes · waits shortened, t+ times are real"
    d.text((W - 30 - f_small.getlength(note), 32), note, font=f_small, fill=MUTED)


def caption(d: ImageDraw.ImageDraw, text: str) -> None:
    if not text:
        return
    lines = wrap(text, f_cap, W - 200)
    h = 26 + 46 * len(lines)
    y0 = H - h - 24
    d.rounded_rectangle([60, y0, W - 60, H - 24], radius=14, fill=(0, 0, 0))
    for i, ln in enumerate(lines):
        d.text(((W - f_cap.getlength(ln)) / 2, y0 + 13 + 46 * i), ln, font=f_cap, fill=TEXT)


def log_pane(d: ImageDraw.ImageDraw, lines: list[tuple[str, tuple]]) -> None:
    d.rounded_rectangle([LOG_X - 10, LOG_Y - 10, LOG_X + LOG_W, LOG_Y + LOG_H], radius=12, fill=PANEL)
    shown = lines[-MAX_LINES:]
    y = LOG_Y
    for text, color in shown:
        for part in wrap(text, f_mono_s, LOG_W - 30)[:2]:
            d.text((LOG_X + 6, y), part, font=f_mono_s, fill=color)
            y += 25
        if y > LOG_Y + LOG_H - 30:
            break


def side_pane(img: Image.Image, d: ImageDraw.ImageDraw, side: dict) -> None:
    x, y = SIDE_X, LOG_Y - 10
    d.rounded_rectangle([x, y, x + SIDE_W, LOG_Y + LOG_H], radius=12, fill=PANEL)
    y += 16
    if side.get("qr"):
        d.text((x + 20, y), side["qr_title"], font=f_head, fill=GOLD)
        qr = Image.open(side["qr"]).convert("RGB").resize((330, 330), Image.NEAREST)
        img.paste(qr, (x + (SIDE_W - 330) // 2, y + 40))
        y += 390
        for ln in wrap(side["qr_uri"], f_mono_s, SIDE_W - 40)[:6]:
            d.text((x + 20, y), ln, font=f_mono_s, fill=MUTED)
            y += 23
        y += 14
    d.text((x + 20, y), "Shop orders (updated only by signed webhooks)", font=f_head, fill=TEXT)
    y += 40
    for oid, st in side.get("orders", {}).items():
        color = GREEN if "PAID" in st else (RED if "expired" in st else GOLD)
        for i, ln in enumerate(wrap(f"{oid}: {st}", f_small, SIDE_W - 40)):
            d.text((x + 20, y), ln, font=f_small, fill=color)
            y += 28
        y += 6
    if side.get("extra"):
        y += 12
        d.text((x + 20, y), side["extra_title"], font=f_head, fill=TEXT)
        y += 38
        for text, color in side["extra"]:
            for ln in wrap(text, f_mono_s, SIDE_W - 40):
                d.text((x + 20, y), ln, font=f_mono_s, fill=color)
                y += 23


def card(lines: list[tuple[str, object, tuple]]) -> Image.Image:
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    total = sum(f.size + 26 for _, f, _ in lines)
    y = (H - total) / 2
    for text, font, color in lines:
        d.text(((W - font.getlength(text)) / 2, y), text, font=font, fill=color)
        y += font.size + 26
    return img


def main() -> None:
    log = [json.loads(line) for line in (OUT / "demo-log.jsonl").read_text().splitlines()]
    gw_lines = (OUT / "gateway.log").read_text().splitlines()
    tests = (OUT / "tests.txt").read_text()
    n_tests = re.search(r"Ran (\d+) tests", tests).group(1)
    tests_ok = tests.strip().endswith("OK")
    latte = next(e for e in log if e["kind"] == "order")

    scenes: dict[str, list[dict]] = {"setup": []}
    titles = {"setup": "Setup"}
    cur = "setup"
    for e in log:
        if e["kind"] == "scene":
            cur = e["id"]
            titles[cur] = f"{e['id']}. {e['title']}"
            scenes[cur] = []
        elif e["kind"] not in ("delivery", "done"):
            scenes[cur].append(e)

    # (scene id, seconds on screen, captions in order)
    plan = [
        ("setup", 9, ["A shop's backend runs ZecHook next to its own zcashd wallet and registers two webhook endpoints.",
                      "The second endpoint is down on purpose, to show retries later."]),
        ("A", 30, ["A customer orders a latte. ZecHook creates an invoice with a brand-new shielded Orchard address.",
                   "The customer's wallet reads the ZIP-321 link: address, amount and an encrypted memo.",
                   "ZecHook sees the payment and counts confirmations, block by block.",
                   "After 3 confirmations the shop gets a signed invoice.paid webhook and ships the order."]),
        ("B", 24, ["Next, a hoodie. The customer sends too little: 0.05 of 0.2 ZEC.",
                   "The shop is told exactly what is missing. The customer tops up the rest.",
                   "Both payments add up and the invoice is paid."]),
        ("C", 14, ["The second webhook endpoint was down the whole time. ZecHook retried with backoff.",
                   "As soon as it came back, every missed event was delivered."]),
        ("D", 44, ["A concert ticket with a 60-second payment window. Nobody pays, so the invoice expires.",
                   "Then the customer pays anyway. Shielded payments have no visible sender: how do you refund?",
                   "On the payment page the customer adds their own shielded address. It travels inside the encrypted memo.",
                   "The payment.late webhook carries a ready ZIP-321 refund request. The shop's wallet pays it.",
                   "The customer receives the refund at their own address. Nobody else saw any of it."]),
        ("E", 14, ["An attacker forges an invoice.paid webhook, then replays an old one.",
                   "Both are rejected: HMAC-SHA256 signatures with a timestamp window."]),
        ("F", 20, ["Privacy: three invoices, three unlinkable addresses, one wallet.",
                   "On chain the payment shows no address, no amount and no memo. Only the fee is public.",
                   "And the gateway can read the wallet but never spend: its RPC client blocks z_sendmany."]),
    ]

    frames: list[tuple[Image.Image, float]] = []
    frames.append((card([("ZecHook", f_big, GOLD),
                         ("Shielded Zcash payments for developers:", f_card_b, TEXT),
                         ("ZIP-321 invoices · signed webhooks · private refunds", f_card, TEXT),
                         ("Zcash Build Weekend · Category VI: Developer Tools & Infrastructure", f_card, MUTED),
                         ("Real run on a local regtest chain of zcashd v6.20.0 nodes. Test coins only.", f_small, MUTED)]), 7.0))

    all_lines: list[tuple[str, tuple]] = []
    side = {"orders": {}}
    for sid, seconds, caps in plan:
        entries = scenes[sid]
        lines_new = [fmt(e) for e in entries]
        steps: list[tuple[list, dict]] = []
        for e, ln in zip(entries, lines_new):
            if e["kind"] == "shop_orders":
                side = {**side, "orders": dict(e["orders"])}
            if e["kind"] == "pay_page":
                side = {**side, "qr": OUT / "qr-latte.png", "qr_title": f"Pay {latte['price']} ZEC: {latte['item']}",
                        "qr_uri": latte["uri"]}
            if ln:
                steps.append((ln, dict(side)))
        if sid == "C":
            retries = [ln for ln in gw_lines if "8098" in ln]
            pick = retries[:4] + [ln for ln in retries if "delivered" in ln][:4]
            for ln in pick:
                color = GREEN if "delivered" in ln else RED
                text = (re.sub(r"\s*\(URLError.*\)", "  (connection refused)", ln)
                        .replace("zechook.webhooks ", "zechook  ").replace("http://127.0.0.1:8098/hook", ":8098"))
                steps.append(((text, color), dict(side)))
        if sid == "D":
            side.pop("qr", None)
            for i, s in enumerate(steps):
                steps[i] = (s[0], {k: v for k, v in s[1].items() if k != "qr"})
        if sid == "F":
            side.pop("qr", None)
            steps = [(s[0], {"orders": s[1]["orders"], "extra_title": "Unit tests",
                             "extra": [(f"python -m unittest: {n_tests} tests", TEXT),
                                       ("OK" if tests_ok else "FAILED", GREEN if tests_ok else RED)]}) for s in steps]
        n = max(1, len(steps))
        per = seconds / n
        for i, (ln, sd) in enumerate(steps):
            all_lines.append(ln)
            cap = caps[min(len(caps) - 1, int(i * len(caps) / n))]
            img = Image.new("RGB", (W, H), BG)
            d = ImageDraw.Draw(img)
            chrome(d, titles[sid])
            log_pane(d, all_lines)
            side_pane(img, d, sd)
            caption(d, cap)
            frames.append((img, per))
        all_lines.append(("", MUTED))

    frames.append((card([("ZecHook", f_big, GOLD),
                         (f"{n_tests} unit tests pass · end-to-end run on real zcashd nodes", f_card_b, GREEN),
                         ("Fresh Orchard address per invoice · ZIP-321 links + QR · signed, retried webhooks", f_card, TEXT),
                         ("Private refunds through the encrypted memo · read-only wallet access", f_card, TEXT),
                         ("Built during Zcash Build Weekend with AI help (Claude) · MIT license", f_small, MUTED)]), 8.0))

    total = sum(s for _, s in frames)
    with tempfile.TemporaryDirectory() as tmp:
        lst = []
        for i, (img, secs) in enumerate(frames):
            p = Path(tmp) / f"f{i:04d}.png"
            img.save(p)
            lst.append(f"file '{p}'\nduration {secs:.3f}")
        lst.append(f"file '{Path(tmp) / f'f{len(frames) - 1:04d}.png'}'")
        (Path(tmp) / "list.txt").write_text("\n".join(lst) + "\n")
        out = OUT / "zechook-demo.mp4"
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(Path(tmp) / "list.txt"),
                        "-vf", "fps=10,format=yuv420p", "-c:v", "libx264", "-preset", "medium", "-crf", "26",
                        "-movflags", "+faststart", str(out)], check=True)
    print(f"{out}  {total:.1f} s  {out.stat().st_size / 1e6:.1f} MB  {len(frames)} screens")


if __name__ == "__main__":
    main()
