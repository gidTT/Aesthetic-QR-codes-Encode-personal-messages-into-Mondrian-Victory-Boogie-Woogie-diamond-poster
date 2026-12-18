# Aesthetic-QR-codes-Encode-personal-messages-into-Mondrian-Victory-Boogie-Woogie-diamond-poster

# mvbw-codec

**Encode personal messages into Mondrian *Victory Boogie Woogie*-inspired diamond posters—and decode them back from PNGs or camera photos.**
<p align="center">
  <img src="dense.png" width="400" alt="Preview">
</p>
*Inspired by Loe M. G. Feijs's generative Victory Boogie Woogie algorithm (`LMG-Feijs` of which an improved version [written in Processing 4 and in Python] can be found in
https://github.com/gidTT/Generator-for-aesthetic-Piet-Mondrian-Victory-Boogie-Woogie-diamonds-video-recording-paint-process)

Built by **AGY** (Antigravity).*

---

## Overview

`mvbw-codec` turns short personal texts—birthdays, greetings, quotes, dates, or short URLs—into a 45°-rotated lozenge artwork featuring Mondrian's signature red/blue/white/black planes, yellow Broadway rhythm bands, and edge `Mini` patterns. Unlike traditional QR codes, the poster is self-contained artwork that can be exported as infinitely scalable **SVG** (for framing/printing) or **PNG**, and decoded later from a phone photo.

### Key Features
- **Zero-dependency Python 3 core:** Pure-Python Reed-Solomon $GF(256)$ error/erasure correction (`mvbw_rs.py`), PNG reader/writer, homography solver, and diamond corner detector (`mvbw_codec.py`).
- **Camera-resilient design:**
  - **4 tip anchors + white pads** (`TOP=Red`, `RIGHT=Blue`, `BOTTOM=Yellow`, `LEFT=Black`) resolve 90°/180°/270° rotation, detect mirrored images, and calibrate colors under warm/cool indoor lighting.
  - **Paired 3-bit color encoding** keeps ~44% open white space and flags invalid color pairs as Reed-Solomon **erasures**.
  - **Full-resolution edge refinement** snaps onto the diamond border for accurate decoding even under tilt, perspective distortion, blur, and JPEG compression.
- **Automatic grid scaling:** Automatically chooses the smallest grid preset that fits your message on `encode` and auto-detects the grid on `decode`.

---

## Capacity & Grid Presets

| Grid Preset | RS Codeword | Max Raw UTF-8 | Max 7-bit ASCII | Max Compressible Text |
| :--- | :--- | :--- | :--- | :--- |
| **`38`** *(default for short texts)* | `RS(93, 65)` (28 parity bytes) | 62 bytes | 70 chars | ~85 chars |
| **`46`** | `RS(150, 106)` (44 parity bytes) | 102 bytes | 116 chars | ~140+ chars |
| **`54`** | `RS(210, 150)` (60 parity bytes) | 146 bytes | 166 chars | ~200+ chars |

---

## Requirements

- **Python 3.10+** (standard library only)
- **Optional:** [ImageMagick](https://imagemagick.org/) (`magick` or `convert` in `PATH`) if you want `decode` to read `JPG`, `WebP`, `HEIC`, `SVG`, or auto-orient EXIF camera photos. (Pure PNG and PPM files work with Python alone.)

---

## Usage

### Encode a poster (PNG + print-ready SVG)

```bash
# Auto-select grid density and write poster.png + poster.svg
python3 mvbw_codec.py encode "Happy 30th Birthday, Anna! - 16.12.1996" -o poster.png --svg

# Add a subtle caption below the SVG diamond and set pixel size
python3 mvbw_codec.py encode "Stay curious, stay bold!" -o card.png --svg --size 1600 --caption "For Anna"

# Force a specific grid preset (38, 46, or 54) and custom SVG filename
python3 mvbw_codec.py encode "Short note" -o note.png --svg print_version.svg --grid 46
```

### Decode from an image or phone photo

```bash
# Works with PNG, JPG, WebP, SVG, or PPM (grid preset is auto-detected)
python3 mvbw_codec.py decode poster.png
python3 mvbw_codec.py decode phone_photo.jpg
```

### Run the automated test suite

```bash
python3 test_mvbw.py
```

### Running examples

```bash
$ python3  mvbw_codec.py encode \
"Happy 60th Birthday, Éliza! May your days be full of color, music, curiosity, and bold adventures in 2ø27!" \
-o longtext.png --svg
Wrote PNG: longtext.png (grid=46)
Wrote SVG: longtext.svg

$ python3 mvbw_codec.py decode longtext.png
Happy 60th Birthday, Éliza! May your days be full of color, music, curiosity, and bold adventures in 2ø27!

$ python3  mvbw_codec.py encode \
"—éñΩЖ中あ😀€♥漢字مرحباשלוםनमस्ते✓∞üößçøåλπδфяиния日本語한어ال界àèìòùáíóúñü" \
-o dense.png --svg --grid 54
Wrote PNG: dense.png (grid=54)
Wrote SVG: dense.svg

$ python3 mvbw_codec.py decode dense.png
—éñΩЖ中あ😀€♥漢字مرحباשלוםनमस्ते✓∞üößçøåλπδфяиния日本語한어ال界àèìòùáíóúñü
``
---

## Project Files

- `mvbw_codec.py` — Layout engine, payload framing (raw UTF-8 / 7-bit ASCII / raw deflate + CRC-16), SVG/PNG renderer, corner detector, color calibrator, and CLI.
- `mvbw_rs.py` — Pure-Python $GF(256)$ Reed-Solomon encoder and error/erasure decoder.
- `test_mvbw.py` — Unit and simulated camera-photo distortion tests (rotation, perspective warp, dark wood background, blur, warm color cast, and JPEG compression).
