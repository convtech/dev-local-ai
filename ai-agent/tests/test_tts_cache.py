import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import config
import tts


class CacheTouchTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patcher = mock.patch.object(config, "TTS_DIR", Path(tmp.name))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.made = 0

    async def make(self) -> bytes:
        self.made += 1
        return b"\x00\x00" * 100

    async def test_first_use_synthesizes_and_reuse_does_not(self):
        path_no_ext = await tts._cached("k1", "text", self.make)
        await tts._cached("k1", "text", self.make)
        self.assertEqual(self.made, 1)
        self.assertTrue(Path(path_no_ext + ".wav").exists())

    async def test_reuse_refreshes_file_time_so_retention_keeps_active_phrases(self):
        path = Path(await tts._cached("k1", "text", self.make) + ".wav")
        long_ago = path.stat().st_mtime - 30 * 86400
        os.utime(path, (long_ago, long_ago))
        await tts._cached("k1", "text", self.make)
        self.assertGreater(path.stat().st_mtime, long_ago + 29 * 86400)


if __name__ == "__main__":
    unittest.main()
