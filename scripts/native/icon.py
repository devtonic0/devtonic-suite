"""Render all sizes with the bundled, lockfile-pinned Pillow. Build time only."""
from pathlib import Path
import sys

from PIL import Image


out = Path(sys.argv[1])
image = Image.open(Path(__file__).with_name('icon.png')).convert('RGBA')
image.resize((256, 256), Image.Resampling.LANCZOS).save(out / 'suite.png')
if sys.platform == 'darwin':
    image.save(out / 'suite.icns')
if sys.platform == 'win32':
    image.save(out / 'suite.ico')
