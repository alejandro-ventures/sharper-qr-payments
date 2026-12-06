#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Sharper QR Payments (Swiss).

Extract the payment payload from a photo/scan of a Swiss QR-bill, regenerate a
flawless machine-readable QR code, and QA-verify that the regenerated code
carries EXACTLY the information that was decoded - plus structural checks
(IBAN mod-97, QR-reference check digit, amount/currency format).

Every payment rides on this data. QA is a hard gate, not a warning.

Usage:
  python qr_bill.py IMAGE [IMG...] [--out DIR] [--full] [--lang de|fr|en]

Exit codes: 0 all QA passed | 1 QA failure | 2 no QR found | 3 dependency error
"""
import argparse
import csv
import os
import re
import sys
from datetime import datetime

ROOT = os.path.dirname(os.path.abspath(__file__))
WF = os.path.dirname(ROOT)
RUNLOG = os.path.join(WF, "output", "run-log.csv")

try:
    import cv2
    from stdnum import iban as _std_iban
    from stdnum.ch import esr as _std_esr
    from PIL import Image, ImageDraw, ImageFont, JpegImagePlugin  # noqa: F401
    import qrcode
    from qrcode.constants import ERROR_CORRECT_M
except ImportError as e:
    print(f"Missing dependency: {e}\n"
          f"Install with: {os.path.join(WF, '.venv', 'Scripts', 'python.exe')} -m pip install -r requirements.txt")
    sys.exit(3)

try:  # pinned in requirements.txt; missing/broken install degrades to cv2-only (noted on failure)
    import zxingcpp
except Exception:
    zxingcpp = None

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

IMAGES = (".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp")

# ---------------------------------------------------------------- helpers
def norm(s: str) -> str:
    return s.replace("\r\n", "\n").replace("\r", "\n").strip("\n")


def _decode_variant(im):
    """cv2 detect on one image variant; returns text or None."""
    try:
        txt, _, _ = cv2.QRCodeDetector().detectAndDecode(im)
    except cv2.error:
        return None
    return txt or None


def _decode_at(bgr, f):
    if f == 1.0:
        im = bgr
    else:
        interp = cv2.INTER_AREA if f < 1 else cv2.INTER_LINEAR
        im = cv2.resize(bgr, None, fx=f, fy=f, interpolation=interp)
    gray = cv2.cvtColor(im, cv2.COLOR_BGR2GRAY) if im.ndim == 3 else im
    for variant in (gray, im, cv2.createCLAHE(2.0, (8, 8)).apply(gray)):
        if variant.ndim != 2:
            continue
        txt = _decode_variant(variant)
        if txt:
            return txt
    return None


def _zxing_at(bgr, f):
    """zxing-cpp QR read at one scale; returns (SPC text or None, error or None)."""
    if zxingcpp is None:
        return None, None
    if f == 1.0:
        im = bgr
    else:
        interp = cv2.INTER_AREA if f < 1 else cv2.INTER_LINEAR
        im = cv2.resize(bgr, None, fx=f, fy=f, interpolation=interp)
    try:
        for r in zxingcpp.read_barcodes(im, formats=zxingcpp.BarcodeFormat.QRCode):
            if r.text and r.text.startswith("SPC"):
                return r.text, None
    except Exception as e:  # never crash a payment run; the error is surfaced in the failure note
        return None, str(e)
    return None, None


def decode_payload(path):
    """Multi-scale/variant QR detection. Returns (payload, note)."""
    bgr = cv2.imread(path)
    if bgr is None:
        return None, "unreadable image"
    for f in (1.0, 0.75, 0.6, 0.5, 0.85, 1.5, 0.4, 0.3, 0.25, 2.0):
        txt = _decode_at(bgr, f)
        if txt and txt.startswith("SPC"):
            return txt, f"scale x{f}"
    # cv2.QRCodeDetector fails on blurry/perspective phone photos where
    # real scanner stacks (ZXing) still read the code; sweep zxing-cpp next.
    if zxingcpp is None:  # stale venv: say so instead of failing silently
        return None, "no QR-bill payload found (zxing fallback unavailable)"
    zx_err = None
    for f in (1.0, 0.75, 0.5, 0.3):
        txt, err = _zxing_at(bgr, f)
        zx_err = zx_err or err
        if txt and txt.startswith("SPC"):
            return txt, f"zxing x{f}"
    if zx_err:
        return None, f"no QR-bill payload found (zxing error: {zx_err})"
    return None, "no QR-bill payload found"


def iban_ok(iban: str) -> bool:
    return _std_iban.is_valid(re.sub(r"\s+", "", iban).upper())


def reference_verdict(kind: str, ref: str):
    if kind == "NON":
        return True, "unstructured reference (no checksum)"
    if kind == "QRR":
        if not re.fullmatch(r"\d{27}", ref):
            return False, f"expected 27 digits, got {len(ref)}"
        ok = _std_esr.is_valid(ref)
        return ok, f"ESR check digit {'valid' if ok else 'INVALID'}"
    if kind == "SCOR":
        ok = bool(re.fullmatch(r"RF[0-9A-Z]{2,23}", ref.upper()))
        return ok, "creditor reference " + ("structure ok" if ok else "malformed")
    return False, f"unknown reference type {kind}"


def grp(ref: str) -> str:
    if re.fullmatch(r"\d{27}", ref):
        return ref[:2] + " " + " ".join(ref[i:i + 5] for i in range(2, len(ref), 5))
    return ref


def struct(lines):
    rt = next((i for i, l in enumerate(lines) if l in ("QRR", "SCOR", "NON") and i >= 10), None)
    amt_i = next((i for i, l in enumerate(lines[: rt if rt is not None else len(lines)])
                  if re.fullmatch(r"\d{1,13}\.\d{2}", l)), None)
    epd = next((i for i, l in enumerate(lines) if l == "EPD"), None)
    ib_i = next((i for i, l in enumerate(lines[:8]) if re.match(r"^[A-Z]{2}\d{2}", l)), 3)
    name_i = next((i for i, l in enumerate(lines[ib_i + 2:ib_i + 9], ib_i + 2) if l), ib_i + 2)
    return dict(rt=rt, amt_i=amt_i, epd=epd, ib_i=ib_i, name_i=name_i)


# ---------------------------------------------------------------- artwork
def make_qr(payload: str, box: int = 12):
    qr = qrcode.QRCode(error_correction=ERROR_CORRECT_M, box_size=box, border=4)
    qr.add_data(payload)
    qr.make(fit=True)
    return qr.make_image(fill_color="black", back_color="white").convert("RGB"), qr.version, qr.modules_count


def roundtrip_crop(path, box, payload: str):
    """Verify the QR as embedded in a larger document: crop its region and require the
    exact payload at several scales. cv2's detector is erratic w.r.t. white padding
    around the code, so several pad widths are swept; data must be identical in all."""
    bgr = cv2.imread(path)
    if bgr is None:
        return False, "unreadable output file"
    x0, y0, x1, y1 = box
    best = (False, "no decode")
    for pad in (0, 8, 16, 28, 40):
        a, b = max(0, y0 - pad), min(bgr.shape[0], y1 + pad)
        c, d = max(0, x0 - pad), min(bgr.shape[1], x1 + pad)
        sub = bgr[a:b, c:d]
        good, scales = 0, []
        for f in (1.0, 1.5, 2.0, 0.75, 0.5):
            im = cv2.resize(sub, None, fx=f, fy=f,
                            interpolation=cv2.INTER_AREA if f < 1 else cv2.INTER_LINEAR) if f != 1.0 else sub
            txt = _decode_at(im, 1.0)
            if txt is None:
                continue
            if norm(txt) != norm(payload):
                return False, "payload MISMATCH in embedded QR"
            good += 1
            scales.append(f)
        if good >= 2:
            return True, f"embedded QR payload identical at {good} scales (pad {pad})"
        if good == 1:
            best = (False, f"only 1 scale at pad {pad}")
    return best[0], best[1] if best[1] != "no decode" else "embedded QR never decoded cleanly"


def roundtrip_ok(path: str, payload: str):
    """The full artifact must re-decode to the IDENTICAL payload at several scales."""
    bgr = cv2.imread(path)
    if bgr is None:
        return False, "unreadable output file"
    good, notes = 0, []
    for f in (1.0, 0.75, 0.5, 1.5, 2.0, 0.33):
        txt = _decode_at(bgr, f)
        if txt is None:
            continue
        if norm(txt) != norm(payload):
            return False, f"payload MISMATCH at x{f}"
        good += 1
    if good < 2:
        return False, f"decodable at only {good} scale(s)"
    return True, f"payload identical at {good} scales"


def add_swiss_cross(img, frac=0.20):
    im = img.copy()
    w, _ = im.size
    d = ImageDraw.Draw(im)
    s = int(w * frac)
    x0 = y0 = (w - s) // 2
    d.rectangle([x0, y0, x0 + s, y0 + s], fill="white", outline="black", width=max(2, s // 60))
    arm, th = int(s * 0.62), int(s * 0.30)
    cx, cy = x0 + s // 2, y0 + s // 2
    d.rectangle([cx - th // 2, cy - arm // 2, cx + th // 2, cy + arm // 2], fill="black")
    d.rectangle([cx - arm // 2, cy - th // 2, cx + arm // 2, cy + th // 2], fill="black")
    return im


def _font(bold, px):
    try:
        return ImageFont.truetype(os.path.join(r"C:\Windows\Fonts",
                                               "arialbd.ttf" if bold else "arial.ttf"), px)
    except OSError:
        return ImageFont.load_default()


LABELS = {
    "de": dict(title="Zahlteil", acct="Konto / Zahlbar an", ref="Referenz",
               extra="Zusatzliche Informationen", by="Zahlbar durch"),
    "fr": dict(title="Section paiement", acct="Compte / Payable à", ref="Référence",
               extra="Informations supplémentaires", by="Payable par"),
    "en": dict(title="Payment part", acct="Account / Payable to", ref="Reference",
               extra="Extra information", by="Payable by"),
}


def _debtor(lines, st):
    """Ultimate-debtor (payable-by) lines. Empirical SPC layout: a typed 'S'/'K' address
    block after the currency line; fallback scans for any typed block before the reference."""
    anchors = []
    if st["amt_i"] is not None and st["amt_i"] + 2 < len(lines) and lines[st["amt_i"] + 2] in ("S", "K"):
        anchors.append(st["amt_i"] + 2)
    for i, l in enumerate(lines):
        if l in ("S", "K") and i > 10 and i + 5 < len(lines) and (st["rt"] is None or i < st["rt"]):
            if i not in anchors:
                anchors.append(i)
    for a in anchors:
        seg = lines[a + 1:a + 6]
        if seg and seg[0]:
            name = seg[0]
            street = " ".join(x for x in seg[1:3] if x)
            city = " ".join(x for x in seg[3:5] if x)
            return [x for x in (name, street, city) if x]
    return [""]


def payment_part(payload, lang, out_png, out_pdf):
    L = LABELS[lang]
    mm = lambda v: int(round(v * 300 / 25.4))  # noqa: E731
    W, H = mm(210), mm(105)
    lines = [l.strip() for l in norm(payload).split("\n")]
    st = struct(lines)
    img = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(img)
    x = mm(8)
    while x < mm(202):  # tear-off dashes
        d.line([x, mm(6), x + mm(2.2), mm(6)], fill="black", width=max(1, mm(0.3)))
        x += mm(4.5)
    d.text((mm(12), mm(9)), L["title"], font=_font(True, mm(6.5)), fill="black")
    target = mm(44)
    _, _, nmod = make_qr(payload, 1)
    unit = max(2, target // (nmod + 8))  # integer px per module -> no resampling aliasing
    qr, _, _ = make_qr(payload, unit)
    img.paste(qr, (mm(11), mm(20)))

    ib, nm = st["ib_i"], st["name_i"]
    ref = lines[st["rt"] + 1] if st["rt"] is not None and st["rt"] + 1 < len(lines) else ""
    ustrd = lines[st["epd"] - 1] if st["epd"] not in (None, 0) else ""
    amt = lines[st["amt_i"]] if st["amt_i"] is not None else ""

    yy = [mm(20)]
    x = mm(66)

    def block(title, rows):
        y = yy[0]
        d.text((x, y), title, font=_font(True, mm(3.8)), fill="black")
        y += mm(6)
        for t in rows:
            if t:
                d.text((x, y), t, font=_font(False, mm(4.2)), fill="black")
            y += mm(6)
        yy[0] = y + mm(3)

    acct_rows = [lines[ib], lines[nm] if nm < len(lines) else "",
                 " ".join(x for x in lines[nm + 1:nm + 3] if x) if nm + 2 < len(lines) else "",
                 " ".join(x for x in lines[nm + 3:nm + 5] if x) if nm + 4 < len(lines) else ""]
    block(L["acct"], acct_rows[:4])
    block(L["ref"], [grp(ref)])
    block(L["extra"], [ustrd])
    debtor = _debtor(lines, st)
    block(L["by"], debtor)
    ccy = lines[st["amt_i"] + 1] if st["amt_i"] is not None and st["amt_i"] + 1 < len(lines) and re.match(r"^[A-Z]{3}$", lines[st["amt_i"] + 1]) else "CHF"
    d.text((mm(12), mm(80)), (ccy + "  " + amt) if amt else "", font=_font(True, mm(5.5)), fill="black")
    img.save(out_png, dpi=(300, 300))
    img.save(out_pdf, resolution=300)
    side = qr.size[0]
    return (mm(11), mm(20), mm(11) + side, mm(20) + side)


# ---------------------------------------------------------------- core
def unique_path(dirpath, name):
    base, ext = os.path.splitext(name)
    cand = os.path.join(dirpath, name)
    n = 2
    while os.path.exists(cand):
        cand = os.path.join(dirpath, f"{base}-{n}{ext}")
        n += 1
    return cand


def process(path, outdir, full, lang):
    print(f"\n=== {path}")
    raw, note = decode_payload(path)
    if raw is None:
        print(f"[QA] FAIL extract: {note}")
        return 2, None
    print(f"[extract] {note}")  # provenance: which decoder/scale read the payload

    lines = [l.strip() for l in norm(raw).split("\n")]
    st = struct(lines)
    checks = []

    def qa(name, ok, detail=""):
        checks.append(bool(ok))
        print(f"[QA] {'PASS' if ok else 'FAIL'} {name} {detail}".rstrip())

    def field(i):
        return lines[i] if i < len(lines) else ""

    print("--- decoded fields (check these against the paper bill!)")
    for i, l in enumerate(lines):
        if l:
            print(f"  [{i:2}] {l}")
    print("---")

    qa("spc-header", len(lines) >= 20 and lines[0] == "SPC", f"({len(lines)} fields)")
    qa("version-02xx", field(1).startswith("02"), f"({field(1)})")
    iban = field(st["ib_i"])
    qa("iban-mod97", iban_ok(iban), f"({iban})")
    qa("creditor-present", bool(field(st['name_i'])), f"({field(st['name_i'])})")

    if st["rt"] is None:
        qa("reference-check", False, "(no QRR/SCOR/NON marker)")
    else:
        ok, detail = reference_verdict(lines[st["rt"]], field(st["rt"] + 1))
        qa("reference-check", ok, f"({lines[st['rt']]} {field(st['rt']+1)}: {detail})")

    if st["amt_i"] is None:
        print("[QA] note: no amount encoded - enter it manually in e-banking")
        amt = ccy = ""
    else:
        amt, ccy = lines[st["amt_i"]], field(st["amt_i"] + 1)
        qa("amount-and-currency", ccy in ("CHF", "EUR"), f"({ccy} {amt})")

    key = re.sub(r"[^A-Za-z0-9]", "", (field(st["name_i"]).split() or ["QR"])[0]) or "QR"
    stem = f"QR_{key}_{ccy}{amt}" if amt else f"QR_{key}"
    plain_path = unique_path(outdir, stem + ".png")

    img, _, _ = make_qr(raw)
    img.save(plain_path)
    ok, detail = roundtrip_ok(plain_path, raw)
    qa("roundtrip-plain", ok, f"({os.path.basename(plain_path)}: {detail})")

    artifacts = [plain_path]
    if ok:  # only build extras on a healthy base
        with open(plain_path.replace(".png", ".payload.txt"), "w", encoding="utf-8") as fh:
            fh.write(raw)
        if full:
            for frac in (0.20, 0.17, 0.23):
                cand = unique_path(outdir, stem + "_cross.png")
                add_swiss_cross(img, frac).save(cand)
                cok, _ = roundtrip_ok(cand, raw)
                if cok:
                    qa("roundtrip-cross", True, f"({os.path.basename(cand)}, frac={frac})")
                    artifacts.append(cand)
                    break
                os.remove(cand)
            else:
                qa("roundtrip-cross", False, "(no variant verified)")
            pp_png = unique_path(outdir, f"PaymentPart_{key}_{ccy}{amt}.png")
            pp_pdf = pp_png.replace(".png", ".pdf")
            try:
                box = payment_part(raw, lang, pp_png, pp_pdf)
                pok, pdet = roundtrip_crop(pp_png, box, raw)
                qa("roundtrip-payment-part", pok, f"({os.path.basename(pp_png)}: {pdet})")
                if pok:
                    artifacts += [pp_png, pp_pdf]
                else:
                    os.remove(pp_png)
                    if os.path.exists(pp_pdf):
                        os.remove(pp_pdf)
            except Exception as e:  # artwork must never block the payment path
                qa("payment-part-render", False, f"(skipped: {e})")

    status = 0 if all(checks) else 1
    print(f"RESULT {'PASS' if status == 0 else 'FAIL'} {os.path.basename(path)} -> "
          f"{os.path.basename(plain_path)} | {key} {ccy} {amt} | qa {sum(checks)}/{len(checks)}")
    return status, dict(path=plain_path, key=key, amount=amt, currency=ccy,
                        checks=f"{sum(checks)}/{len(checks)}", via=note)


def main():
    ap = argparse.ArgumentParser(description="Sharper QR Payments (Swiss)")
    ap.add_argument("inputs", nargs="+", help="image files or folders with photos of QR-bills")
    ap.add_argument("--out", default=None, help="output dir (default: workflow output/)")
    ap.add_argument("--full", action="store_true", help="also cross-logo variant + payment part PNG/PDF")
    ap.add_argument("--lang", default="de", choices=sorted(LABELS), help="payment part labels")
    a = ap.parse_args()

    files = []
    for x in a.inputs:
        if os.path.isdir(x):
            files += [os.path.join(x, f) for f in sorted(os.listdir(x))
                      if os.path.splitext(f)[1].lower() in IMAGES]
        elif os.path.isfile(x):
            files.append(x)
        else:
            print(f"skip (not found): {x}")
    files = sorted(dict.fromkeys(os.path.abspath(f) for f in files))
    if not files:
        print("no input images"); return 3

    outdir = os.path.abspath(a.out) if a.out else os.path.join(WF, "output")
    os.makedirs(outdir, exist_ok=True)
    print(f"Sharper QR Payments - {len(files)} file(s) -> {outdir}")

    results, worst = [], 0
    for f in files:
        try:
            status, info = process(f, outdir, a.full, a.lang)
        except Exception as e:
            print(f"[QA] FAIL runtime-error: {e}")
            status, info = 1, None
        results.append((f, status, info))
        worst = max(worst, status)

    ok = sum(1 for _, s, _ in results if s == 0)
    print(f"\nSUMMARY {ok}/{len(results)} bills passed QA")
    os.makedirs(os.path.dirname(RUNLOG), exist_ok=True)
    with open(RUNLOG, "a", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        for f, s, info in results:
            w.writerow([datetime.now().isoformat(timespec="seconds"), "sharper-qr-payments",
                        os.path.basename(f),
                        {0: "PASS", 1: "QA-FAIL", 2: "NO-QR"}.get(s, "ERR"),
                        f"{info['key']} {info['currency']} {info['amount']} qa {info['checks']} via {info['via']}"
                        if info else "-"])
    return worst


if __name__ == "__main__":
    sys.exit(main())
