"""The Hyprland overlay lists only real diffs from Omarchy's input defaults."""
from pathlib import Path
import unittest


REPO = Path(__file__).resolve().parents[1]
INPUT = REPO / 'packages/hypr/.config/hypr/input.lua'
PASSTHROUGH = REPO / 'packages/hypr/.config/hypr/passthrough.lua'


class InputOverrideTests(unittest.TestCase):
    def setUp(self):
        self.text = INPUT.read_text()

    def test_layers_on_omarchy_defaults_with_reasons(self):
        self.assertIn('/usr/share/omarchy/default/hypr/input.lua', self.text)
        self.assertIn('List only settings that', self.text)
        self.assertIn('hl.config({', self.text)

    def test_contains_only_real_overrides(self):
        self.assertIn('sensitivity = 0.35', self.text)
        self.assertIn('tap_to_click = true', self.text)
        self.assertIn('drag_3fg = 1', self.text)
        self.assertIn('scroll_factor = 0.2', self.text)
        self.assertNotIn('natural_scroll', self.text)
        self.assertNotIn('clickfinger_behavior', self.text)
        for keyboard in ('repeat_rate', 'repeat_delay', 'numlock_by_default',
                         'kb_layout', 'kb_options'):
            self.assertNotIn(keyboard, self.text)

    def test_four_finger_swipes_focus_workspaces(self):
        gestures = [line.strip() for line in self.text.splitlines()
                    if line.strip().startswith('hl.gesture(')]
        self.assertEqual(gestures, [
            'hl.gesture({ fingers = 3, direction = "left", action = "unset" })',
            'hl.gesture({ fingers = 3, direction = "right", action = "unset" })',
            'hl.gesture({ fingers = 4, direction = "left", action = "unset" })',
            'hl.gesture({ fingers = 4, direction = "right", action = "unset" })',
            'hl.gesture({ fingers = 4, direction = "left", action = function() hl.dispatch(hl.dsp.focus({ workspace = "r-1" })) end })',
            'hl.gesture({ fingers = 4, direction = "right", action = function() hl.dispatch(hl.dsp.focus({ workspace = "r+1" })) end })',
        ])
        self.assertNotIn('hl.dsp.window.move', self.text)
        self.assertNotIn('direction = "up"', self.text)
        self.assertNotIn('direction = "down"', self.text)

    def test_input_loads_passthrough_override(self):
        self.assertIn('pcall(require, "hypr.passthrough")', self.text)
        self.assertIn("module 'hypr.passthrough' not found", self.text)
        self.assertIn('error(err, 0)', self.text)
        self.assertNotIn('require("hypr.passthrough")', self.text)


class PassthroughOverrideTests(unittest.TestCase):
    def setUp(self):
        self.text = PASSTHROUGH.read_text()

    def test_documents_why_override_exists(self):
        self.assertIn('/usr/share/omarchy/default/hypr', self.text)
        self.assertIn('Remmina', self.text)
        self.assertIn('Super', self.text)
        self.assertIn('Command', self.text)

    def test_defines_super_f12_passthrough_submap_toggle(self):
        self.assertIn('hl.bind("SUPER + F12", hl.dsp.submap("passthrough")', self.text)
        self.assertIn('description = "Toggle remote passthrough"', self.text)
        self.assertIn('hl.define_submap("passthrough", function()', self.text)
        self.assertIn('hl.bind("SUPER + F12", hl.dsp.submap("reset")', self.text)
        self.assertIn('description = "Exit remote passthrough"', self.text)
        self.assertIn('end)', self.text)
        # Override-only: no unrelated Hyprland config blocks or legacy .conf syntax.
        self.assertNotIn('hl.config(', self.text)
        self.assertNotIn('hl.unbind(', self.text)
        self.assertNotIn('bindd =', self.text)
