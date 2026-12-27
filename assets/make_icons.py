#!/usr/bin/env python3
"""Generate the Pulse app icon files from the master drawing.

Outputs (in this assets/ dir):
  macmcp-icon.png   1024 px master (Pulse app icon)
  macmcp-icon.icns  macOS .app icon (built from the master)
  macmcp-icon.ico   Windows .exe icon (built from the master)

The Pulse app icon is the same mark as the tray icon (item 9), larger:
dark navy rounded square with a subtle vertical gradient and a green
pulse/heartbeat line. The tray icon itself is drawn in code
(tray_ui.py make_icon) — these files are only the .app / .exe icon.
Run: python3 assets/make_icons.py
"""
from PIL import Image, ImageDraw
import os

HERE = os.path.dirname(os.path.abspath(__file__))
SIZE = 1024
GREEN = (46, 160, 67, 255)
TOP = (37, 50, 74)      # #25324a
BOTTOM = (26, 35, 52)    # #1a2334


def app_pulse(size: int = SIZE) -> Image.Image:
    s = size / 512.0  # geometry below is the 512 px design, scaled
    grad = Image.new("RGB", (size, size))
    gd = ImageDraw.Draw(grad)
    for y in range(size):
        t = y / (size - 1)
        c = tuple(int(TOP[i] + (BOTTOM[i] - TOP[i]) * t) for i in range(3))
        gd.line([(0, y), (size, y)], fill=c)
    mask = Image.new("L", (size, size), 0)
    md = ImageDraw.Draw(mask)
    md.rounded_rectangle([0, 0, size - 1, size - 1], radius=int(112 * s), fill=255)
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.paste(grad, (0, 0), mask)
    d = ImageDraw.Draw(out)
    pts = [(112, 288), (192, 288), (224, 144), (264, 400), (304, 288), (400, 288)]
    pts = [(int(x * s), int(y * s)) for x, y in pts]
    d.line(pts, fill=GREEN, width=int(30 * s), joint="curve")
    return out


def main() -> None:
    master = app_pulse(SIZE)
    master.save(os.path.join(HERE, "macmcp-icon.png"))
    # macOS .icns (Pillow writes the standard sizes from the master).
    master.save(os.path.join(HERE, "macmcp-icon.icns"))
    # Windows .ico (256 down to 16).
    master.save(os.path.join(HERE, "macmcp-icon.ico"), format="ICO",
                sizes=[(256, 256), (128, 128), (64, 64), (48, 48),
                       (32, 32), (16, 16)])
    print("wrote macmcp-icon.png, macmcp-icon.icns, macmcp-icon.ico")


if __name__ == "__main__":
    main()
