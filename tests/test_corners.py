import unittest

from f1engineer.corners import corner_at, sector_boundaries


class TestCorners(unittest.TestCase):
    def test_bahrain(self):
        self.assertEqual(corner_at(3, 1000), "Turn 3")          # lap-2 mistake, real session
        self.assertEqual(corner_at(3, 3597), "the exit of Turn 11")  # the real spin
        self.assertEqual(corner_at(3, 1900), "Turns 5 to 7")
        self.assertEqual(corner_at(3, 4900), "Turns 14 and 15")
        self.assertIsNone(corner_at(3, 100))                    # pit straight
        self.assertEqual(sector_boundaries(3), (1800, 4001))

    def test_unknown_track_or_out_lap(self):
        self.assertIsNone(corner_at(99, 500))
        self.assertIsNone(corner_at(3, -200))

    def test_2023_calendar_tracks_have_maps(self):
        from f1engineer.packets import TRACKS
        calendar = ["Bahrain", "Jeddah", "Melbourne", "Baku", "Miami", "Imola", "Monaco",
                    "Catalunya", "Montreal", "Austria", "Silverstone", "Hungaroring", "Spa",
                    "Zandvoort", "Monza", "Singapore", "Suzuka", "Losail", "Texas", "Mexico",
                    "Brazil", "Las Vegas", "Abu Dhabi"]
        ids = {name: tid for tid, name in TRACKS.items()}
        missing = [n for n in calendar if sector_boundaries(ids[n]) is None]
        self.assertEqual(missing, [])


if __name__ == "__main__":
    unittest.main()
