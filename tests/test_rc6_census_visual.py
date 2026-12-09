"""Regression for values in native top-layer dialogs: no production data or network."""
from copy import deepcopy
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest

from playwright.sync_api import sync_playwright
from rc6_census_journal import expected_cohorts, verify_journal
from rc6_census_visual import END_MASK, START_MASK, photo, safe_photo, visible_copy
from rc6_trader_dashboard.components import fields, table
from rc6_trader_dashboard.projection import Page


DAY = '2026-12-04'


def journal_fixture():
    positions, rows = [], []
    for i, currency in enumerate(('ARS', 'USD'), 1):
        positions.append({'paper_id': str(i), 'identity': ['TEST', 'ACCIONES', 'BYMA', currency, 'T1'],
                          'strategy_version': 'test', 'closed_at': DAY+'T19:05:00Z', 'status_at_end': 'CLOSED',
                          'reconciled': True, 'net_pnl': str(-i), 'entry_cost': '0.015', 'exit_cost': '0.015',
                          'fills': [{'id': i, 'in_session': True}]})
        rows.append({'currency': currency, 'family': 'ACCIONES', 'strategy': 'test',
                     'sample_size': 1, 'net_pnl': str(-i), 'costs': '0.03'})
    spot = {'session': DAY, 'source': 'PRODUCTION_PAPER', 'positions': positions,
            'fill_denominator': {'n': 2, 'distinct_ids': 2, 'orphan': 0}}
    scope = {'session': DAY, 'session_ledgers': {'spot_exits': [['release', 'ACCIONES', 'CLOSED', 'PRODUCTION_PAPER', 2]]}}
    columns = fields('currency|Moneda;strategy|Estrategia;sample_size|Muestra (trades)|number;net_pnl|PnL neto|money;costs|Costos|money')
    html = table(Page('fixture', rows, 2, 'AVAILABLE'), 'Journal de la rueda · ART', columns,
                 fields('family|Familia'), aggregate=True)
    html += "<script>document.addEventListener('click',e=>{const b=e.target.closest('[data-detail-dialog]');if(b)document.getElementById(b.getAttribute('aria-controls')).showModal()})</script>"
    return {'closed_session_audit': scope, 'spot_execution': spot}, html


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

    def test_capture_refusal_preserves_the_visible_review_without_a_png(self):
        from unittest.mock import patch

        with TemporaryDirectory() as root:
            to = Path(root) / 'deferred.png'
            with patch('rc6_census_visual.photo', side_effect=ValueError('CAPTURE_REDACTION_UNVERIFIED')):
                self.assertEqual(safe_photo(None, to, []), 'REDACTION_CHANGED_NO_IMAGE')
            self.assertFalse(to.exists())
        readout = visible_copy('Motivo\n  Sin evaluar\n  cuenta privada', {'Motivo', 'Sin evaluar'})
        self.assertEqual(readout['public_copy'], ['Motivo', 'Sin evaluar'])
        self.assertEqual(readout['lines_read'], 3)
        self.assertEqual(readout['private_or_unlisted_lines'], 1)


    def test_selected_journal_reads_each_currency_and_rejects_amount_drift(self):
        runtime, html = journal_fixture()
        page = self.browser.new_page(viewport={'width': 800, 'height': 1100})
        try:
            page.set_content(html)
            result = verify_journal(page, runtime, DAY)
            self.assertEqual((result['state'], result['matched_positions'], result['by_currency']),
                             ('MATCHED', 2, {'ARS': 1, 'USD': 1}))
            for column, failed, intact in [('net_pnl', 'net_match', 'costs_match'),
                                          ('exit_cost', 'costs_match', 'net_match')]:
                with self.subTest(column=column):
                    wrong = deepcopy(runtime)
                    wrong['spot_execution']['positions'][0][column] = '999.95'
                    result = verify_journal(page, wrong, DAY)
                    self.assertEqual((result['state'], result[failed], result[intact]), ('NO_VERIFICADO', False, True))
        finally:
            page.close()

    def test_empty_journal_requires_an_available_table(self):
        runtime, _ = journal_fixture()
        runtime['spot_execution'].update(positions=[], fill_denominator={'n': 0, 'distinct_ids': 0, 'orphan': None})
        runtime['closed_session_audit']['session_ledgers']['spot_exits'] = []
        page = self.browser.new_page()
        try:
            for projection in (Page('fixture', [], 0, 'AVAILABLE'), Page('fixture', reason='PERFORMANCE_READ_ERROR')):
                page.set_content(table(projection, 'Journal de la rueda · ART', fields('currency|Moneda')))
                if projection.state == 'AVAILABLE':
                    self.assertEqual(verify_journal(page, runtime, DAY)['state'], 'MATCHED')
                else:
                    with self.assertRaisesRegex(ValueError, 'JOURNAL_TABLE_SOURCE_UNAVAILABLE'):
                        verify_journal(page, runtime, DAY)
        finally:
            page.close()

    def test_selected_journal_requires_physical_denominators(self):
        runtime, _ = journal_fixture()
        for problem in ('spot_exits', 'orphan', 'duplicate_fill', 'source', 'date'):
            with self.subTest(problem=problem):
                bad = deepcopy(runtime)
                spot = bad['spot_execution']
                if problem == 'spot_exits':
                    bad['closed_session_audit']['session_ledgers']['spot_exits'][0][-1] = 3
                elif problem == 'orphan':
                    spot['fill_denominator']['orphan'] = 1
                elif problem == 'duplicate_fill':
                    spot['positions'][1]['fills'][0]['id'] = spot['positions'][0]['fills'][0]['id']
                elif problem == 'source':
                    spot['source'] = 'TEST_OTHER'
                else:
                    spot['session'] = '2026-12-03'
                with self.assertRaisesRegex(ValueError, 'JOURNAL_SQL_DENOMINATOR_'):
                    expected_cohorts(bad, DAY)


if __name__=='__main__':
    unittest.main()
