---
name: sharper-qr-payments
description: >-
  Turn a photo/scan of a Swiss QR-bill into a flawless, machine-readable payment QR for
  e-banking upload. Extracts the payment payload, regenerates the QR, and hard-QA's it:
  byte-identical payload round-trip, IBAN mod-97, ESR reference check digit, amount/currency.
  Offline, deterministic, no AI in the loop.
argument-hint: "Path(s) to bill photo(s) or folder; optional --out DIR --full"
requires-python: "3.10+"
network: none
destructive: none — reads inputs read-only, only writes new files
gates: ["overwriting an existing output set", "submitting the payment in e-banking (human, always)"]
---

# sharper-qr-payments

Swiss QR-bills in, verified payment QRs out. These are **payments**: the QA gate is
mandatory, never advisory.

## Environment
Own venv at `.venv/` (gitignored), deps pinned in `requirements.txt`
(opencv-python, pillow, qrcode, python-stdnum, zxing-cpp)`.

## Run
```
.venv\Scripts\python.exe scripts\qr_bill.py <image|folder...> [--out DIR] [--full] [--lang de|fr|en]
```
- Default output: this workflow's `output/`. Pass `--out` when the user wants the files
  next to themselves (e.g. a `UBS-QR` folder in Downloads).
- The **plain QR PNG** is the primary deliverable. `--full` adds the cross-logo variant and
  a payment-part replica (PNG + PDF) for uploaders that want a whole document section.

## QA contract — critical, this moves money
1. Every check prints `[QA] PASS/FAIL`; the run exits 0 only when all pass. **Never hand over
   artifacts from a `RESULT FAIL` / `SUMMARY n/n<n` run without saying which check failed.**
2. The round-trip check re-decodes every generated image and requires the payload to be
   **identical** to what the source QR contained; IBAN and reference checksums are validated
   via `python-stdnum` (the reference implementations).
3. **Visual cross-check is part of QA**: compare the printed `decoded fields` block against
   the bill image — creditor name, IBAN, reference digits, amount, currency. The machine can
   only verify internal consistency; the agent's eyes verify it matches the paper.
4. If the user states expected values, check each one against the field dump explicitly.
5. No amount in the QR? Say so — it must be typed manually in e-banking.

## Outputs
`QR_<Creditor>_CHF<amount>.png` + `.payload.txt` (exact decoded payload, utf-8);
with `--full`: `_cross.png`, `PaymentPart_*_{png,pdf}`.

## Logging
Each run appends to `output/run-log.csv`. Log tokens per house convention afterwards:
`python _core/token-tracker/tracker.py log --workflow sharper-qr-payments --action <action> --source local`.
