import gzip, http.client, json, sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'engine'))
from phoenixrelayvoice import _read_json

class Reply:
    def __init__(self, body, incomplete=False):
        self.body=body; self.incomplete=incomplete
    def read(self):
        if self.incomplete:
            raise http.client.IncompleteRead(self.body, len(self.body)+1402)
        return self.body

class RelayVoiceReadTests(unittest.TestCase):
    def test_complete_gzip_json(self):
        body=gzip.compress(json.dumps({'ok':True}).encode())
        self.assertEqual(_read_json(Reply(body)), {'ok':True})
    def test_incomplete_read_salvages_complete_gzip_json(self):
        body=gzip.compress(json.dumps({'ok':True,'events':[]}).encode())
        self.assertEqual(_read_json(Reply(body, True)), {'ok':True,'events':[]})
    def test_incomplete_truncated_json_rejected(self):
        with self.assertRaises(Exception):
            _read_json(Reply(b'{"ok":', True))

if __name__=='__main__': unittest.main()
