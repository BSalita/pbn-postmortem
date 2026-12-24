"""The browser keeps the report's tables as long as the report keeps its place on the page. Reading a game must not move it."""
import pathlib
import unittest
from unittest.mock import patch

import streamlit as st
from streamlit.testing.v1 import AppTest

import pbn_postmortem_api_client as api
from mlBridge.mlBridgePostmortemLib import PostmortemBase
from test_page_game_switch import game


def _report(page):
    """In place of the report's tables."""
    st.container().text(f'Report of {len(st.session_state.df)} boards')


class ReportPlaceTests(unittest.TestCase):
    def setUp(self):
        self.read = []      # the games that were read: address, sample count, whether a saved one was calculated again
        self.games = {'first.pbn': game([1, 2, 3]), 'second.pbn': game([7, 8])}
        for patcher in (
            patch.object(api, 'generate', self.generate),
            patch.object(api, 'postmortem_dataframe', self.games.__getitem__),
            patch.object(PostmortemBase, 'write_standard_report', _report),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.page = AppTest.from_file(str(pathlib.Path(__file__).with_name('postmortem_pbn_streamlit.py')), default_timeout=60)

    def generate(self, url, *, sd_samples, force):
        self.read.append((url, sd_samples, force))
        if url not in self.games:
            raise api.PbnApiClientError('no such file')
        return {'key': url, 'warning': 'Two boards were left out.' if url == 'second.pbn' else None}

    def click(self, widget, boards):
        """The report's place in the main window after a click."""
        widget.run()
        self.assertEqual(([one.value for one in self.page.exception], [one.value for one in self.page.error]), ([], []))
        places = [place for place, block in self.page.main.children.items()
                  if any(node.type == 'text' and node.value == f'Report of {boards} boards' for node in block)]
        self.assertEqual(len(places), 1)
        return places[0]

    def test_the_report_stays_where_it_is(self):
        self.page.query_params['url'] = 'first.pbn'
        self.page.run()
        address = lambda: self.page.sidebar.text_input(key='create_sidebar_text_input_url_key')
        samples = lambda: self.page.sidebar.number_input(key='single_dummy_sample_count_number_input')
        sql = lambda: self.page.sidebar.checkbox(key='sql_query_checkbox')
        places = [
            self.click(self.page.sidebar.button(key='create_sidebar_go_button_key').click(), 3),
            self.click(sql().check(), 3),
            self.click(address().input('second.pbn'), 2),
            self.click(sql().uncheck(), 2),
            self.click(samples().set_value(12), 2),
            self.click(self.page.sidebar.button(key='Summarize_Briefly').click(), 2),
        ]
        self.assertEqual(len(set(places)), 1, places)
        self.assertEqual(self.read, [('first.pbn', 10, False)] * 2 + [('second.pbn', 10, False), ('second.pbn', 12, True)])

    def test_what_is_said_while_a_game_is_read(self):
        """The warning stands above the report until the next click, as before. An address that can't be read is asked once."""
        self.page.run()
        self.click(self.page.sidebar.text_input(key='create_sidebar_text_input_url_key').input('second.pbn'), 2)
        self.assertEqual([one.value for one in self.page.main.warning], ['Two boards were left out.'])
        self.assertIn('Selected URL: second.pbn', [one.value for one in self.page.main.text])
        self.page.sidebar.text_input(key='create_sidebar_text_input_url_key').input('wrong.pbn').run()
        self.page.run()
        self.assertEqual([one.value for one in self.page.error], ['no such file'])
        self.assertEqual([url for url, *_ in self.read], ['second.pbn', 'wrong.pbn'])


if __name__ == '__main__':
    unittest.main()
