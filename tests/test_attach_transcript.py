"""Toets voor attach-transcript.py: het audio-adres komt uit een feed en is dus niet te vertrouwen."""
import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

BIN = Path(__file__).resolve().parent.parent / "bin"
sys.path.insert(0, str(BIN))
spec = importlib.util.spec_from_file_location("attach_transcript", BIN / "attach-transcript.py")
at = importlib.util.module_from_spec(spec)
spec.loader.exec_module(at)


class DownloadAudio(unittest.TestCase):
    def probeer(self, url):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(sys, "stderr"), \
             mock.patch.object(at.urllib.request, "urlopen", side_effect=OSError) as direct, \
             mock.patch.object(at.subprocess, "run",
                               return_value=SimpleNamespace(returncode=1, stderr="", stdout="")) as ytdlp:
            at.download_audio(url, Path(tmp) / "a.mp3")
        return direct, ytdlp

    def test_alleen_webadressen(self):
        for url in ("--exec=touch x", "--exec=touch x.mp3", "file:///etc/hosts.mp3", " https://a.nl/x", ""):
            direct, ytdlp = self.probeer(url)
            self.assertFalse(direct.called or ytdlp.called, url)

    def test_webadres_staat_achter_het_einde_van_de_opties(self):
        _, ytdlp = self.probeer("https://voorbeeld.nl/aflevering")
        self.assertEqual(ytdlp.call_args.args[0][-2:], ["--", "https://voorbeeld.nl/aflevering"])


if __name__ == "__main__":
    unittest.main()
