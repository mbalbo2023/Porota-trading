"""Regression for values in native top-layer dialogs: no production data or network."""
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest

from playwright.sync_api import sync_playwright
from rc6_census_visual import END_MASK, START_MASK, photo


class CapturePrivacy(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pw = sync_playwright().start()
        executable = shutil.which('google-chrome') or shutil.which('chromium')
        cls.browser = cls.pw.chromium.launch(executable_path=executable)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()

    def test_native_modal_source_and_pixels(self):
        page = self.browser.new_page(viewport={'width':500,'height':380})
        try:
            fixture = '''<style>* {font: 16px monospace} dialog {width:320px} i::before {content:attr(data-fixture)}</style>
                <p>Fuentes</p><p id=b>private XXXXXX</p><dialog><h2>Detalle</h2><p class=s>private XXXXXX</p>
                <i data-fixture="private XXXXXX"></i><input value="private XXXXXX"><span>Estado de lectura</span>
                <button>Cerrar detalle</button></dialog><script>document.querySelector('dialog').showModal()</script>'''
            allowed = ['Fuentes','Detalle','Estado de lectura','Cerrar detalle']
            with TemporaryDirectory() as root:
                imgs=[]
                for marker in ['112233','332211']:
                    page.set_content(fixture.replace('XXXXXX',marker))
                    self.assertTrue(page.locator('dialog').evaluate("d=>d.matches(':modal')"))
                    page.evaluate(START_MASK,allowed)
                    self.assertNotIn(marker,page.locator('dialog').inner_text())
                    self.assertTrue(page.evaluate(END_MASK,allowed))
                    self.assertIn(marker,page.locator('dialog').inner_text())
                    path=Path(root)/('proof-'+marker+'.png'); photo(page,path,allowed); imgs.append(path.read_bytes())
                self.assertEqual(imgs[0],imgs[1])
        finally:
            page.close()

    def test_mutation_rejects_before_png_is_saved(self):
        page=self.browser.new_page()
        try:
            page.set_content('<dialog open><p>private</p></dialog>')
            page.evaluate(START_MASK,[])
            page.locator('dialog').evaluate("el=>el.append(document.createTextNode('late value'))")
            self.assertFalse(page.evaluate(END_MASK,[]))
        finally:
            page.close()


if __name__=='__main__':
    unittest.main()
