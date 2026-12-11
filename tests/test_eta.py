import unittest
from card_desk import PhaseETA, SearchTimes


class ETATests(unittest.TestCase):
    def test_parallel_inventory_estimates_use_bytes_on_each_drive(self):
        times = SearchTimes()
        for now in (0, 2, 4):
            times.observe("Source", now * 10, 200, now)
            times.observe("Destination", now, 1000, now)
        self.assertEqual(times.label(4), "About 17m left")
        times.finish("Destination")
        self.assertEqual(times.label(4), "About 16s left")
        times.observe("Destination", 0, 0, 4)
        self.assertEqual(times.label(4), "Estimating time left…")
        times.finish("Destination")
        self.assertEqual(times.label(21), "Estimating time left…")
        times.observe("Destination", 1001, 1000, 22)
        times.observe("Source", 0, 0, 22)
        self.assertEqual(times.label(22), "")

    def test_phases_and_stalls(self):
        eta=PhaseETA()
        eta.observe("Indexing",40,None,0)
        self.assertEqual(eta.label(1),"")
        for now in (2,4,6):
            eta.observe("Comparing",now*5,100,now)
        self.assertEqual(eta.label(6),"About 14s left")
        self.assertEqual(eta.label(22),"Estimating time left…")
        eta.observe("Copying",10,100,23)
        self.assertEqual(eta.label(23),"Estimating time left…")

    def test_rate_change_and_deferred_bytes(self):
        eta=PhaseETA()
        for now in range(41):
            eta.observe("Copying",min(now,10)+max(0,now-10)*2,100,now)
        self.assertEqual(eta.label(40),"About 15s left")
        eta.observe("Copying",70,80,40)
        self.assertEqual(eta.label(40),"About 5s left")
        eta.observe("Copying",80,80,45)
        self.assertEqual(eta.label(45),"")
