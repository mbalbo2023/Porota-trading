"""Render the actual two live timelines and distinguish ledger from trigger provenance."""
from datetime import datetime, timezone
from unittest import TestCase
from xml.etree import ElementTree

from rc6_trader_dashboard.components import EVIDENCE, definition_list, fields, timeline

AT = '2026-12-21T15:17:00+00:00'


class VisualClockSourceTests(TestCase):
    def test_every_rendered_timeline_clock_is_bound_to_the_actual_instant(self):
        events = [{'as_of':AT, 'symbol': f'S{i}', 'state':'HOT', 'reason':'observed'} for i in range(5)]
        tree = ElementTree.fromstring(timeline(events))
        clocks = tree.findall('.//time')
        self.assertEqual(len(clocks),5)
        for node in clocks:
            self.assertEqual(datetime.fromisoformat(node.get('datetime','')),datetime.fromisoformat(AT))
            self.assertEqual(node.text, '21/12/2026 12:17:00 ART')
        unknown = ElementTree.fromstring(timeline([{'as_of': None, 'symbol':'S', 'state':'HOT'}]))
        self.assertEqual(unknown.findall('.//time'),[])
        self.assertTrue(unknown.findall('.//span[@class="unverified-reason"]'))

    def test_first_label_source_is_recorded_ledger_not_market_book(self):
        row = {'source':'PRODUCTION_PAPER','currency':'ARS','as_of':AT,'trigger':{
            'cause':'STOP_PAPER','evaluated_at':AT,'book_at':AT,'received_at':AT,'threshold_price':'5',
            'bid':'4.9','bid_size':'100','market_source':'IOL_REST'}}
        tree=ElementTree.fromstring(definition_list(row,fields('trigger|Primer libro disparador')+EVIDENCE))
        # Browser audit enumerates the nested dt labels in document order and
        # first occurrence wins. Duplicate generic Fuente obscures ledger origin.
        visible={}
        for parent in tree.iter('div'):
            label=parent.find('dt'); value=parent.find('dd')
            if label is not None and value is not None:
                visible.setdefault(label.text,''.join(value.itertext()))
        self.assertEqual(visible['Fuente'],'PRODUCTION_PAPER')
        self.assertEqual(visible['Fuente del libro disparador'],'IOL_REST')
