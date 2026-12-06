# sharper-qr-payments

Turn a photo of a Swiss QR-bill into a payment QR code that e-banking accepts.

E-banking uploaders reject photos of QR-bills all the time. The bill sits at an angle, the
paper is curled, the print is light, and the scanner gives up. This tool reads the payment
data out of the QR code directly, mints a new code from it, and checks that the new code
decodes to the same bytes, checksums included.

It was written after UBS rejected photos of two bills in a row; the regenerated codes went
through on the first try.

Payments move money, so the tool treats a failed check as a failed run: it exits 0 only
when everything passes.

## How it works

1. **Extract** - multi-scale, multi-variant OpenCV detection locates the QR and reads the
   `SPC/0200...` payload deterministically, with a zxing-cpp fallback sweep for blurry
   or skewed phone photos OpenCV's decoder cannot read. The payload is kept verbatim.
2. **Validate** - structure (SPC header, version), IBAN mod-97 checksum and the QR
   reference check digit via [`python-stdnum`](https://github.com/arthurdejong/python-stdnum)
   (the reference implementations), plus amount/currency format and creditor presence.
3. **Regenerate** - a brand-new QR at error-correction level M (the level the Swiss
   QR-bill standard calls for) with a proper 4-module quiet zone.
4. **Round-trip QA** - every generated artifact is re-decoded at several scales and the
   payload must be identical to the extracted one. The payment-part replica is verified
   on the embedded-QR crop, because the legibility of the code is what matters, not the
   sheet it sits on.

## The QA gate

The run exits 0 only when every check passes:

```
[QA] PASS spc-header (31 fields)
[QA] PASS version-02xx (0200)
[QA] PASS iban-mod97 (CH9300762011623852957)
[QA] PASS creditor-present (Acme AG)
[QA] PASS reference-check (QRR 000000001234567890123456785: ESR check digit valid)
[QA] PASS amount-and-currency (CHF 123.45)
[QA] PASS roundtrip-plain (QR_Acme_CHF123.45.png: payload identical at 6 scales)
[QA] PASS roundtrip-cross (QR_Acme_CHF123.45_cross.png, frac=0.2)
[QA] PASS roundtrip-payment-part (PaymentPart_Acme_CHF123.45.png: embedded QR payload identical at 5 scales (pad 0))
RESULT PASS bill-photo.jpg -> QR_Acme_CHF123.45.png | Acme CHF 123.45 | qa 9/9
```

The machine can only verify internal consistency. Whether the decoded data matches the
paper is for your eyes: compare the field dump against the bill before you pay. A
well-formed bill's QR already contains the amount and the payer, so there is nothing to
retype either.

`example/` holds a synthetic bill photo, everything the tool produced from it, and the
`.payload.txt` audit trail.

## Install

Python 3.10 or newer.

```
git clone https://github.com/alejandro-ventures/sharper-qr-payments.git
cd sharper-qr-payments
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt   # Windows
# .venv/bin/pip install -r requirements.txt               # Linux/macOS
```

## Usage

```
.venv\Scripts\python scripts\qr_bill.py bill.jpg [more.jpg aFolder\ --out OUT --full --lang de]
```

| Option | Meaning |
|---|---|
| `--out DIR` | output directory (default: `output/` next to the script) |
| `--full` | also write the cross-logo variant and a payment-part replica (PNG + PDF) |
| `--lang de\|fr\|en` | labels for the payment-part replica |

Inputs are image files or folders of them (`png jpg jpeg tif tiff bmp webp`). PDFs are
not read; render the page to an image first.

Outputs: `QR_<Creditor>_<CUR><amount>.png` - the one to upload - plus
`QR_..._cross.png`, `PaymentPart_...png/.pdf` with `--full`, and a `.payload.txt`
containing the exact decoded payload for the audit trail. Every run appends to
`output/run-log.csv`.

The plain QR PNG is the primary deliverable; it is what e-banking uploaders want. The
cross variant carries the Swiss-flag mark, the payment part is a full
"Zahlteil / Section paiement" sheet for uploaders that expect a document section.

## Agent integration

`SKILL.md` (in `.github/sharper-qr-payments/`) is a ready-made agent contract: a
harness-agnostic description of the pipeline, its gates, and the rule that artifacts of a
failed-QA run are never handed over silently. Point your assistant at it, or register the
folder as a skill in agents that support them.

## Design notes

- OpenCV's QR detector is sensitive to scale and padding. The same payload decodes
  cleanly at one resolution and fails at its neighbors; extra white space around an
  embedded code matters as much as its resolution. Extraction sweeps scales and image
  variants, and verification requires stable, identical decodes rather than one lucky
  read. The payment-part check sweeps the crop padding for the same reason.
- OpenCV's detector also gives up entirely on soft, blurry or slightly warped phone
  photos. Extraction therefore falls back to zxing-cpp (ZXing) when the OpenCV sweep
  comes up empty; verification/round-trip stays on OpenCV only. A missing or broken
  zxing-cpp install degrades extraction to OpenCV-only and is called out in the
  failure note; the run log records which decoder read the payload.
- Payloads are re-encoded as-is, line endings included, so the round-trip comparison is
  exact instead of normalized.
- The payment part is drawn with PIL at 300 dpi; its QR uses an integer number of pixels
  per module to avoid resampling artifacts.

## Limitations

- One bill per image.
- Standard Swiss QR-bill layout (`SPC` v2) with QRR / SCOR / NON references. The check
  digit test applies to QRR (ESR checksum) and structurally to SCOR.
- Amount, when encoded, must be `CHF` or `EUR`. A missing amount is legal and reported;
  enter it manually in e-banking.

## License

[MIT](LICENSE)
