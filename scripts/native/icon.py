"""Render all sizes with the bundled, lockfile-pinned Pillow. Build time only."""
from pathlib import Path
import sys

from PIL import Image, ImageDraw


out = Path(sys.argv[1])
image = Image.new('RGBA', (1024, 1024))
draw = ImageDraw.Draw(image)
draw.rounded_rectangle((36, 36, 987, 987), radius=220, fill='#10141d')
draw.line([(258, 262), (516, 512), (258, 762)], width=106, fill='#b6e59e', joint='curve')
draw.rounded_rectangle((530, 667, 799, 772), radius=38, fill='#8cbcff')
image.resize((256, 256), Image.Resampling.LANCZOS).save(out / 'suite.png')
if sys.platform == 'darwin':
    image.save(out / 'suite.icns')
if sys.platform == 'win32':
    image.save(out / 'suite.ico')
