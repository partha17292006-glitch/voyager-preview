"""The station map: the real file, and finding a station or airport by its code."""
import json
import unittest

from agents.routes import DATA
from travel import hubs


class RealFile(unittest.TestCase):
    def test_file(self):
        path = DATA / "rail_hubs.json"
        self.assertLess(path.stat().st_size, 3_000_000)
        data = json.loads(path.read_text(encoding="utf-8"))
        stations = data["stations"]
        for train in data["trains"]:
            self.assertGreaterEqual(len(train.split()), 2)
            self.assertTrue(all(code in stations for code in train.split()))
        for lat, lon, name in stations.values():
            self.assertTrue(6 <= lat <= 38 and 68 <= lon <= 98 and name)
        code = next(iter(stations))
        self.assertEqual(hubs.find("station", code).name, stations[code][2])
        self.assertIsNone(hubs.find("station", "NO SUCH CODE"))


if __name__ == "__main__":
    unittest.main()
