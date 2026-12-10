# Sensor panel design

**Direction:** a compact instrumentation table, using HWiNFO's current/minimum/maximum/average view and Omarchy's own panel chrome. The first view answers which electrical domains are exposed and how the numbers were obtained. It is not a dashboard or a system-wide wattmeter.

- Use a native `KeyboardPanel`, one bar glyph, Electrical, Temperature and All sensors views, collapsible component groups, and a reset control. Close on Escape or outside-click. Preserve scroll and group state across samples; share statistics across views and start fresh on each open.
- Fit the active view's rows and chrome to the anchor monitor using `KeyboardPanel`'s available height. Only the table scrolls when its rows exceed the available space; short tables do not reserve the full monitor height.
- Use `Style` for scale, spacing, and font; `Commons.Color.popups` for the surface and text, and the theme accent for live values and the selection. Use right-aligned tabular readings, subtly shaded group bands, and no charts, gradients, or decorative cards. Group names and status must stay readable without relying on color.
- A source caption describes whether a reading is direct, driver-averaged, firmware telemetry, a counter interval, an estimate, a raw/unmapped input, a request, or a configured limit. HWiNFO profile rows show the unscaled Linux reading and multiplier, with a panel note that physical rail voltages are unverified. Missing values use an em dash plus a reason where known. Limits and negotiated contract values do not get sampling statistics.
- Use English fallback strings through `Translations`, locale-aware number formatting, plain text at hardware-label sinks, and the host's RTL layout and reduced-motion support.
- Check the bar icon and all three views in the native renderer; exercise collapse, reset, dismissal, a permission-denied counter and a small viewport. Treat lack of a physical device as a verification limit, not proof that its data path works on hardware.

See [CPU package power](docs/cpu-package-power.md) for the packaged sampler, permission boundary, and verification scope.
