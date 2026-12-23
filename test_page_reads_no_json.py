"""The page opens no address itself: also one that ends in .json goes to the API, which reads public PBN and LIN files only."""
import json
import pathlib
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import postmortem_pbn_streamlit as page


class SessionState(dict):
    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc

    def __setattr__(self, name, value):
        self[name] = value


class JsonAddressTests(unittest.TestCase):
    def test_a_json_file_on_the_server_is_not_shown(self):
        with tempfile.TemporaryDirectory() as folder:
            saved = pathlib.Path(folder, 'private.json')
            saved.write_text(json.dumps([{'setting': 'a', 'value': 'b'}]), encoding='utf-8')
            for url in (saved.as_uri(), str(saved), saved.as_uri() + '?x=1'):
                state = SessionState(create_sidebar_text_input_url_key=url, single_dummy_sample_count=1)
                refused = page.pbn_api.PbnApiClientError('refused')
                with (
                    self.subTest(url=url[:8]),
                    patch.object(page, 'st', MagicMock(session_state=state)) as st,
                    patch.object(page, 'reset_game_data'),
                    patch.object(page, 'sync_url_params_from_state'),
                    patch.object(page.streamlitlib, 'render_report_status_caption'),
                    patch.object(page.pbn_api, 'generate', side_effect=refused) as generate,
                ):
                    page.change_game_state()
                    st.dataframe.assert_not_called()
                    generate.assert_called_once()


if __name__ == '__main__':
    unittest.main()
