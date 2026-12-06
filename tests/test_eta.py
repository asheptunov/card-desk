import unittest
from card_desk import PhaseETA


class ETATests(unittest.TestCase):
    def test_phases_and_stalls(self):
        eta=PhaseETA()
        eta.observe("Indexing",40,None,0)
        self.assertEqual(eta.label(1),"")
        for now in (2,4,6):
            eta.observe("Comparing",now*5,100,now)
        self.assertEqual(eta.label(6),"About 14s left")
        self.assertEqual(eta.label(22),"Estimating…")
        eta.observe("Copying",10,100,23)
        self.assertEqual(eta.label(23),"Estimating…")

    def test_rate_change_and_deferred_bytes(self):
        eta=PhaseETA()
        for now in range(41):
            eta.observe("Copying",min(now,10)+max(0,now-10)*2,100,now)
        self.assertEqual(eta.label(40),"About 15s left")
        eta.observe("Copying",70,80,40)
        self.assertEqual(eta.label(40),"About 5s left")
        eta.observe("Copying",80,80,45)
        self.assertEqual(eta.label(45),"")
