import json
import os
import unittest
from unittest.mock import Mock, patch

import renderer_switch
from intake_settings import Preferences
from renderer_switch import ViewSwitch


class ViewSwitchTests(unittest.TestCase):
    def test_first_open_passes_locations_without_saving_or_replacing_layout(self):
        with patch.dict(os.environ, {renderer_switch._SESSION: "{}"}):
            switch = ViewSwitch("classic")
            with patch.object(renderer_switch, "_activate", return_value=False), \
                 patch.object(renderer_switch.ctypes, "windll", create=True), \
                 patch.object(renderer_switch.subprocess, "CREATE_NO_WINDOW", 0, create=True), \
                 patch.object(renderer_switch.subprocess, "Popen") as launch:
                switch.open("Card A", "Library B", "disk-id")
            args, kwargs = launch.call_args
            self.assertEqual(args[0][-1], "--classic")
            handoff = kwargs["env"][renderer_switch._SESSION]
            self.assertEqual(json.loads(handoff)["pid"], os.getpid())
            os.environ[renderer_switch._SESSION] = handoff
            returning = ViewSwitch("webgl")
            saved = Preferences(source="Saved source", smooth_scrolling=False)
            with patch.object(Preferences, "load", return_value=saved):
                prefs = returning.preferences()
            self.assertEqual((prefs.source, prefs.destination, prefs.destination_device),
                             ("Card A", "Library B", "disk-id"))
            self.assertFalse(prefs.smooth_scrolling)
            self.assertEqual(saved.source, "Saved source")
            self.assertNotIn(renderer_switch._SESSION, os.environ)

    def test_switch_reuses_starting_child_and_existing_peer(self):
        with patch.dict(os.environ, {renderer_switch._SESSION: '{"pid":123}'}):
            switch = ViewSwitch("webgl")
        with patch.object(renderer_switch, "_activate", return_value=True) as activate, \
             patch.object(renderer_switch.subprocess, "Popen") as launch:
            switch.open("", "", "")
            activate.assert_called_once_with(123, "Card Desk · WebGL trial")
            switch.child = Mock(pid=456)
            switch.child.poll.return_value = None
            # Another click while the child is starting must use that same child.
            activate.return_value = False
            switch.open("", "", "")
            activate.assert_called_with(456, "Card Desk · WebGL trial")
            launch.assert_not_called()
