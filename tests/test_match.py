import sys, unittest
from pathlib import Path
from types import SimpleNamespace as NS
sys.path.insert(0, str(Path(__file__).parents[1]))
import sync


def track(i, artist, title, sec, version=None):
    return NS(id=i, title=title, version=version, duration_ms=sec * 1000, available=True,
              artists=[NS(name=artist)], albums=[NS(id=1)])


class Client:
    def __init__(self, found, catalog=()):
        self.found, self.cat = found, catalog

    def search(self, q, type_, **kw):
        if type_ == "artist":
            return NS(artists=NS(results=[NS(id=7, name=self.cat[0].artists[0].name)] if self.cat else []))
        return NS(tracks=NS(results=self.found))

    def artists_tracks(self, i, page, page_size):
        return NS(tracks=list(self.cat) if page == 0 else [])


class Match(unittest.TestCase):
    def setUp(self):
        sync.CATALOG.clear()
        sync.time = NS(sleep=lambda s: None, time=lambda: 0)

    def find(self, artist, title, sec, found, catalog=()):
        t = sync.find(Client(found, catalog), dict(uri="u", artists=artist, title=title, ms=sec * 1000))
        return t and t.id

    def test_translit_artist(self):
        self.assertEqual(self.find("Kasta", "Вокруг шум", 215, [track(1, "Каста", "Вокруг шум", 215)]), 1)

    def test_translit_title(self):
        self.assertEqual(self.find("Korol i Shut", "Khodit zombi", 116,
                                   [track(1, "Король и Шут", "Тень 11. Ходит зомби", 116)]), 1)

    def test_prefix_beats_other_band(self):
        self.assertEqual(self.find("Korol i Shut", "Дагон", 302, [
            track(1, "Контора Шутов", "Дагон", 302), track(2, "Король и Шут", "Тень 2. Дагон", 302)]), 2)

    def test_other_band_rejected(self):
        self.assertIsNone(self.find("Korol i Shut", "Дагон", 302, [track(1, "Контора Шутов", "Дагон", 302)]))

    def test_same_title_other_artist_rejected(self):
        self.assertIsNone(self.find("Noize MC", "Давай приколемся", 209, [track(1, "КЭННИ", "Давай приколемся", 102)]))

    def test_catalog_fallback(self):
        self.assertEqual(self.find("Noize MC, Чупак", "Давай приколемся", 209, [],
                                   [track(5, "Чупак", "Давай приколемся", 209)]), 5)

    def test_live_not_replaced_by_studio(self):
        self.assertIsNone(self.find("Korol i Shut", "Валет и дама - Live", 188,
                                    [track(1, "Король и Шут", "Валет и дама", 211)]))


if __name__ == "__main__":
    unittest.main()
