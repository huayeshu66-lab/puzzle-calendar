"""Check that the crop is from the chosen page and never overwrites evidence."""
from hashlib import sha256
import importlib.util
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PIL import Image
from pypdf import PdfWriter


def load_proof():
    path = Path(__file__).resolve().parents[1]/'scripts'/'board_proof.py'
    spec = importlib.util.spec_from_file_location('board_proof',path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ProofTest(unittest.TestCase):
    def setUp(self):
        self.proof = load_proof()
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root/'review'
        self.pdf = self.root/'日 历.pdf'
        pdf = PdfWriter()
        pdf.add_blank_page(width=720,height=360)
        pdf.add_blank_page(width=720,height=360).rotate(90)
        pdf.write(self.pdf)

    def test_rotated_page_and_top_left_coordinates(self):
        def renderer(cmd,**kw):
            self.assertEqual(cmd[1:5],['-f','2','-l','2'])
            src = Image.new('RGB',(500,1000),'white')
            src.paste('blue',(100,600,300,900))
            src.save(cmd[-1]+'.png')
        with patch.object(self.proof.subprocess,'run',side_effect=renderer):
            data = self.proof.extract(self.pdf,2,[25.4,152.4,50.8,76.2],self.out,'poppler')
        self.assertEqual(data['pdf_sha256'],sha256(self.pdf.read_bytes()).hexdigest())
        self.assertEqual(data['visual_review'],'pending')
        with Image.open(self.out/'board.png') as im:
            self.assertEqual(im.getpixel((100,150)),(0,0,255))
            self.assertTrue(200<=im.width<=202 and 300<=im.height<=302)

    def test_bounds_and_stale_evidence(self):
        with patch.object(self.proof.subprocess,'run') as render:
            for page,box in [(0,[0,0,1,1]),(2,[0,0,130,120]),(1,[0,0,100,130]),
                             (1,[0,0,0,5]),(1,[0,float('nan'),10,10])]:
                with self.assertRaises(ValueError):
                    self.proof.extract(self.pdf,page,box,self.out,'poppler')
            self.assertFalse(self.out.exists())
            self.out.mkdir()
            previous=self.out/'proof.json'
            previous.write_text('prior',encoding='utf-8')
            with self.assertRaises(ValueError):
                self.proof.extract(self.pdf,1,[1,2,3,4],self.out,'poppler')
            self.assertEqual(previous.read_text(encoding='utf-8'),'prior')
            render.assert_not_called()

    def test_changed_source_not_accepted(self):
        def modify(cmd,**kw):
            Image.new('RGB',(200,100),'white').save(cmd[-1]+'.png')
            self.pdf.write_bytes(b'changed during render')
        with patch.object(self.proof.subprocess,'run',side_effect=modify):
            with self.assertRaisesRegex(ValueError,'PDF changed'):
                self.proof.extract(self.pdf,1,[15,15,20,20],self.out,'poppler')
        self.assertFalse(self.out.exists())
