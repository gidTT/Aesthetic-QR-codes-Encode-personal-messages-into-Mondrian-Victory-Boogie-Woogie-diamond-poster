#!/usr/bin/env python3
"""Automated test suite for mvbw_rs and mvbw_codec (including simulated camera photos)."""

from __future__ import annotations

import random
import shutil
import subprocess
import tempfile
from pathlib import Path

from mvbw_codec import decode_image, main as cli_main, render_png, render_svg
from mvbw_rs import rs_decode, rs_encode


def test_reed_solomon() -> None:
    rng = random.Random(1234)
    msg = b"MVBW Reed-Solomon sanity check!"
    cw = rs_encode(msg, 28)
    assert rs_decode(cw, 28) == (msg, 0)
    for _ in range(25):
        corrupted = bytearray(cw)
        pos = rng.sample(range(len(cw)), 14)
        for p in pos:
            corrupted[p] ^= rng.randint(1, 255)
        dec, nerr = rs_decode(corrupted, 28)
        assert dec == msg and nerr == 14
    for _ in range(25):
        corrupted = bytearray(cw)
        all_p = rng.sample(range(len(cw)), 20)
        er, err = all_p[:12], all_p[12:]
        for p in er + err:
            corrupted[p] ^= rng.randint(1, 255)
        dec, _ = rs_decode(corrupted, 28, erase_pos=er)
        assert dec == msg


def test_clean_roundtrips(tmp: Path) -> None:
    samples = [
        "1996-12-16",
        "Happy 30th Birthday, Anna! - 16.12.1996",
        "Für Leo: Alles Gute zum Geburtstag! 🎂",
        "Stay curious, stay bold, keep dancing to Boogie Woogie!",
        "https://example.org/greeting/anna-1996",
        # Exact 67-char ASCII greeting -> auto-picks grid=38
        ("Happy Birthday Maya! Joy, health, art & music in 2027! - Love, Alex", 38),
        # ~108-char greeting -> auto-picks grid=46
        ("Happy 40th Birthday, Elena! May your days be full of color, music, curiosity, and bold adventures in 2027!", 46),
        # ~155-char greeting -> auto-picks grid=54
        ("Dearest Sam, wishing you a luminous 50th Birthday! Keep building, painting, traveling, and dancing to Victory Boogie Woogie every single day! - All our love", 54),
    ]
    for idx, item in enumerate(samples):
        text, expected_grid = item if isinstance(item, tuple) else (item, None)
        png_path = tmp / f"clean_{idx}.png"
        used_grid = render_png(png_path, text, size=1200)
        if expected_grid is not None:
            assert used_grid == expected_grid, f"Expected grid={expected_grid}, got {used_grid}"
        decoded = decode_image(png_path)
        assert decoded == text, f"Mismatch for sample {idx}: {decoded!r} != {text!r}"


def test_cli_svg_autonaming(tmp: Path) -> None:
    png_out = tmp / "birthday_card.png"
    svg_expected = tmp / "birthday_card.svg"
    msg = "Happy Birthday! 1996-12-16"
    assert cli_main(["encode", msg, "-o", str(png_out), "--svg"]) == 0
    assert png_out.exists()
    assert svg_expected.exists()
    assert decode_image(png_out) == msg


def test_svg_roundtrip(tmp: Path) -> None:
    convert_bin = shutil.which("magick") or shutil.which("convert")
    if convert_bin is None:
        print("Skipping SVG rasterization test (ImageMagick convert not found)")
        return
    text = "Born 1988-07-04 — Celebrate life in primary colors!"
    svg_path = tmp / "poster.svg"
    png_path = tmp / "poster_from_svg.png"
    svg_path.write_text(render_svg(text, size=1200, caption="For Maya"), encoding="utf-8")
    subprocess.run([convert_bin, str(svg_path), str(png_path)], check=True)
    assert decode_image(png_path) == text


def test_simulated_photos(tmp: Path, grid: int = 38) -> None:
    convert_bin = shutil.which("magick") or shutil.which("convert")
    if convert_bin is None:
        print("Skipping simulated photo tests (ImageMagick convert not found)")
        return

    text = (
        "Happy Birthday, Elena! 16.12.2026 - Love, Sam"
        if grid == 38
        else "Dearest Elena, wishing you a bright, bold, joyful Birthday filled with music, art, and laughter! 16.12.2026 - Love, Sam & Alex"
    )
    src_png = tmp / f"source_g{grid}.png"
    used = render_png(src_png, text, size=1200, grid=grid)
    assert used == grid

    scenarios: list[tuple[str, list[str]]] = [
        ("rot90", ["-rotate", "90"]),
        ("rot180", ["-rotate", "180"]),
        ("rot270", ["-rotate", "270"]),
        ("tilt_17deg", ["-background", "white", "-rotate", "17"]),
        (
            "perspective_tilt",
            [
                "-virtual-pixel", "white",
                "-distort", "Perspective",
                "0,0 70,40  1199,0 1110,95  1199,1199 1160,1130  0,1199 35,1165",
            ],
        ),
        (
            "wood_table_bg",
            ["-bordercolor", "#6b4c35", "-border", "130"],
        ),
        (
            "blur_and_jpeg",
            ["-blur", "0x1.5", "-quality", "62"],
        ),
        (
            "warm_lamp_dim",
            ["-modulate", "80,92,100", "-fill", "#ffcc66", "-colorize", "14"],
        ),
        (
            "combined_camera_torture",
            [
                "-background", "white",
                "-rotate", "-14",
                "-virtual-pixel", "white",
                "-distort", "Perspective",
                "0,0 50,60  1199,0 1130,30  1199,1199 1140,1150  0,1199 40,1120",
                "-bordercolor", "#3b322c", "-border", "90",
                "-blur", "0x1.2",
                "-modulate", "86,95,100",
                "-fill", "#ffd888", "-colorize", "10",
                "-quality", "68",
            ],
        ),
    ]

    for name, flags in scenarios:
        ext = "jpg" if any("quality" in f for f in flags) or "blur" in name or "combined" in name else "png"
        out_img = tmp / f"photo_{name}.{ext}"
        cmd = [convert_bin, str(src_png), *flags, str(out_img)]
        subprocess.run(cmd, check=True)
        decoded = decode_image(out_img)
        assert decoded == text, f"[{name}] decoded {decoded!r} != {text!r}"
        print(f"  [PASS] {name}")


def main() -> None:
    test_reed_solomon()
    print("[PASS] Reed-Solomon unit tests")
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        test_clean_roundtrips(tmp)
        print("[PASS] Clean PNG roundtrip tests")
        test_svg_roundtrip(tmp)
        print("[PASS] SVG poster roundtrip test")
        test_simulated_photos(tmp, grid=38)
        test_simulated_photos(tmp, grid=54)
        test_cli_svg_autonaming(tmp)
        print("[PASS] CLI --svg auto-naming test")
    print("ALL TESTS PASSED!")


if __name__ == "__main__":
    main()
