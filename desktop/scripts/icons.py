# /// script
# requires-python = ">=3.11"
# dependencies = ["pillow>=11,<13", "resvg-py>=0.2,<0.4"]
# ///
"""Regenerate desktop icons from the Watchful imp artwork with uv run."""
from pathlib import Path

from PIL import Image
from resvg_py import svg_to_bytes

assets = Path(__file__).resolve().parents[1] / "assets"
png = assets / "chaathans.png"
png.write_bytes(svg_to_bytes(svg_path=str(assets / "chaathans.svg")))
with Image.open(png) as image:
    image.save(assets / "chaathans.icns")
    image.save(assets / "chaathans.ico", sizes=[(n, n) for n in (16, 24, 32, 48, 64, 128, 256)])
    (assets / "msix").mkdir(exist_ok=True)
    for name, size in (("StoreLogo", 50), ("Square44x44Logo", 44), ("Square150x150Logo", 150)):
        image.resize((size, size), Image.Resampling.LANCZOS).save(assets / "msix" / f"{name}.png")
