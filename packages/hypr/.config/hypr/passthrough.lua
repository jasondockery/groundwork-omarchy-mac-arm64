-- Personal Hyprland remote-control passthrough submap (issue #173).
-- Omarchy ships no passthrough submap or SUPER+F12 binding in
-- /usr/share/omarchy/default/hypr. List only settings that differ from
-- upstream defaults.
--
-- Why this exists: when controlling a remote Mac in Remmina, local Hyprland
-- Super shortcuts intercept Command/system chords meant for macOS. Entering
-- the passthrough submap suspends local Super bindings so shortcuts reach the
-- remote Mac; pressing SUPER+F12 again exits back to the normal keymap.
hl.bind("SUPER + F12", hl.dsp.submap("passthrough"), {
  description = "Toggle remote passthrough",
})

hl.define_submap("passthrough", function()
  hl.bind("SUPER + F12", hl.dsp.submap("reset"), {
    description = "Exit remote passthrough",
  })
end)
