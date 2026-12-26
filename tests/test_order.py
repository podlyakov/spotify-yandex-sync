import json, random, sys, unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock
sys.path.insert(0, str(Path(__file__).parents[1]))
import sync


class Playlist:
    """Плейлист Яндекса: номера в одном запросе считаются по исходному списку."""
    def __init__(self, ids):
        self.ids, self.revision = list(ids), 1

    def users_playlists(self, kind):
        return NS(revision=self.revision, tracks=[NS(id=x, album_id=None, track=NS(albums=[NS(id=1)])) for x in self.ids])

    def users_playlists_change(self, kind, diff, revision):
        assert revision == self.revision
        ops = json.loads(diff) if isinstance(diff, str) else diff
        out = []
        for i in range(len(self.ids) + 1):
            for o in ops:
                if o.get("at") == i:
                    assert all(t["albumId"] for t in o["tracks"])
                    out += [t["id"] for t in o["tracks"]]
            if i < len(self.ids) and not any("from" in o and o["from"] <= i < o["to"] for o in ops):
                out.append(self.ids[i])
        self.ids, self.revision = out, self.revision + 1


class Order(unittest.TestCase):
    def test_place(self):
        self.assertEqual(sync.place(["b", "c"], ["a", "b", "c"], 0), 0)       # новый любимый трек сверху
        self.assertEqual(sync.place(["a", "c"], ["a", None, "c"], 1), 1)      # найден позже остальных
        self.assertEqual(sync.place(["a", "b"], ["a", "b", None], 2), 2)      # новый трек в конце плейлиста
        self.assertEqual(sync.place([], [None], 0), 0)

    def run_reorder(self, start, want):
        c = Playlist(start)
        done = {w: {"yandex": w} for w in want if w}
        with mock.patch.object(sync, "load", lambda *a: {"p": {"kind": 1, "done": done}}), \
                mock.patch.object(sync, "spotify", lambda p: ("p", [{"uri": w} for w in want])), \
                mock.patch.object(sync.time, "sleep", lambda s: None), mock.patch("builtins.print"):
            sync.reorder(c, "p")
        return c

    def test_reorder(self):
        rnd = random.Random(1)
        for _ in range(200):
            want = [str(i) for i in range(12)]
            start = rnd.sample(want, 12)
            self.assertEqual(self.run_reorder(start, want).ids, want)

    def test_only_misplaced_move(self):
        c = self.run_reorder(["5", "0", "1", "2", "3", "4"], [str(i) for i in range(6)])
        self.assertEqual((c.ids, c.revision), ([str(i) for i in range(6)], 2))

    def test_own_tracks_kept(self):
        self.assertEqual(sorted(self.run_reorder(["x", "b", "a"], ["a", "b"]).ids), ["a", "b", "x"])


if __name__ == "__main__":
    unittest.main()
