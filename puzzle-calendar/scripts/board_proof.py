"""Render an unsolved PDF page once and extract the playable area for visual review."""
import argparse
from hashlib import sha256
import json
import math
from pathlib import Path
import shutil
import subprocess
import tempfile

from PIL import Image
from pypdf import PdfReader


def extract(pdf, page, box, output, pdftoppm=None):
    """box is (left, top, width, height), in mm from the displayed media box."""
    binary = pdftoppm or shutil.which('pdftoppm')
    if not binary:
        raise ValueError('Poppler pdftoppm unavailable. Set --pdftoppm or inspect the PDF manually.')
    if output.exists():
        raise ValueError('Choose a new review directory. Existing evidence is preserved.')
    pdf = pdf.resolve(strict=True)
    digest = sha256(pdf.read_bytes()).hexdigest()
    reader = PdfReader(pdf)
    if page < 1 or page > len(reader.pages):
        raise ValueError('Page number outside the source PDF')
    sheet = reader.pages[page-1]
    width, height = [float(dim)*float(sheet.user_unit)*25.4/72
                     for dim in (sheet.mediabox.width, sheet.mediabox.height)]
    if sheet.rotation % 180:
        width, height = height, width
    x, y, w, h = box
    if (not all(math.isfinite(n) for n in box) or min(x,y) < 0 or min(w,h) <= 0
            or x+w > width+.001 or y+h > height+.001):
        raise ValueError('Review rectangle must fit inside the displayed page')
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        tmp = Path(tmp)
        subprocess.run([str(binary), '-f',str(page), '-l',str(page), '-singlefile',
                        '-scale-to','2200','-png',str(pdf),str(tmp/'page')],
                       timeout=90, check=True, capture_output=True)
        full = tmp/'page.png'
        crop = tmp/'board.png'
        with Image.open(full) as src:
            sx, sy = src.width/width, src.height/height
            px = [math.floor(x*sx), math.floor(y*sy), min(src.width,math.ceil((x+w)*sx)),
                  min(src.height,math.ceil((y+h)*sy))]
            src.crop(px).save(crop)
        if digest != sha256(pdf.read_bytes()).hexdigest():
            raise ValueError('PDF changed during review. Run again on the final file.')
        receipt = {'page':page, 'box_mm':box, 'box_px':px, 'pdf_sha256':digest,
                   'page_sha256':sha256(full.read_bytes()).hexdigest(),
                   'board_sha256':sha256(crop.read_bytes()).hexdigest(),
                   'visual_review':'pending'}
        (tmp/'proof.json').write_text(json.dumps(receipt,indent=2)+'\n',encoding='utf-8')
        output.mkdir()
        for name in ('page.png','board.png','proof.json'):
            (tmp/name).rename(output/name)
    return receipt


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('pdf',type=Path)
    p.add_argument('--page',required=True,type=int,help='1-based page number')
    p.add_argument('--box-mm',required=True,nargs=4,type=float,metavar=('X','Y','WIDTH','HEIGHT'))
    p.add_argument('--output',required=True,type=Path)
    p.add_argument('--pdftoppm')
    args = p.parse_args()
    try:
        print(json.dumps(extract(args.pdf,args.page,args.box_mm,args.output,args.pdftoppm)))
    except (ValueError,OSError,subprocess.SubprocessError) as exc:
        p.error(str(exc))
