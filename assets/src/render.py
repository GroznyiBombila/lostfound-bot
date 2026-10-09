"""Рендер макетов (SVG) в PNG через headless Chrome/Edge.

    python assets/src/render.py            — все макеты
    python assets/src/render.py banner     — только те, где в имени есть «banner»

В каждый макет на место <!--PARTS--> подставляются общие части (parts.svg.txt):
маскот, вещи, паттерн. Шрифт Unbounded грузится с Google Fonts."""
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.dirname(HERE)
BROWSERS = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
]
FONTS = ("https://fonts.googleapis.com/css2?family=Unbounded:wght@600;700;900"
         "&family=Rubik:wght@500;600;700&display=block")


def size_of(svg: str) -> tuple[int, int]:
    import re
    w = re.search(r'width="(\d+)"', svg).group(1)
    h = re.search(r'height="(\d+)"', svg).group(1)
    return int(w), int(h)


def render(name: str) -> str:
    parts = open(os.path.join(HERE, "parts.svg.txt"), encoding="utf-8").read()
    svg = open(os.path.join(HERE, name + ".svg"), encoding="utf-8").read()
    svg = svg.replace("<!--PARTS-->", parts)
    w, h = size_of(svg)
    page = (f'<!doctype html><html><head><meta charset="utf-8">'
            f'<link rel="stylesheet" href="{FONTS}">'
            f'<style>html,body{{margin:0;width:{w}px;height:{h}px;overflow:hidden}}'
            f'svg{{display:block}}</style></head><body>{svg}</body></html>')
    tmp = os.path.join(tempfile.gettempdir(), f"lf_{name}.html")
    open(tmp, "w", encoding="utf-8").write(page)
    out = os.path.join(OUT, name + ".png")
    browser = next(b for b in BROWSERS if os.path.exists(b))
    subprocess.run([browser, "--headless=new", "--disable-gpu", "--hide-scrollbars",
                    "--force-device-scale-factor=1", f"--window-size={w},{h}",
                    "--virtual-time-budget=10000", f"--screenshot={out}",
                    "file:///" + tmp.replace("\\", "/")],
                   check=True, capture_output=True, timeout=120)
    return out


if __name__ == "__main__":
    flt = sys.argv[1] if len(sys.argv) > 1 else ""
    for f in sorted(os.listdir(HERE)):
        if f.endswith(".svg") and flt in f:
            print("→", render(f[:-4]))
