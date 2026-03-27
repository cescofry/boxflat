# Copyright (c) 2025, Tomasz Pakuła Using Arch BTW

from boxflat.panels.settings_panel import SettingsPanel
from boxflat.connection_manager import MozaConnectionManager
from boxflat.widgets import *
from boxflat.settings_handler import SettingsHandler
from boxflat.telemetry_handler import TelemetryHandler, MOZA_RPM_LEDS, DEFAULT_THRESHOLDS
from boxflat.telemetry_reader import ALL_READERS

from threading import Thread
import time


TELEMETRY_GAMES = [reader_cls().name for reader_cls in ALL_READERS]


class TelemetrySettings(SettingsPanel):
    def __init__(self, button_callback, connection_manager: MozaConnectionManager, hid_handler, settings: SettingsHandler):
        self._settings = settings
        self._handler = TelemetryHandler(connection_manager)
        self._game_label = None
        self._rpm_label = None
        self._max_rpm_label = None
        self._game_combo = None
        self._game_group = None
        self._test_rpm_slider = None
        self._test_max_rpm_slider = None

        super().__init__("Telemetry", button_callback, connection_manager, hid_handler)

        # Subscribe to handler events
        self._handler.subscribe("rpm-update", self._on_rpm_update)
        self._handler.subscribe("game-detected", self._on_game_detected)
        self._handler.subscribe("game-lost", self._on_game_lost)

        # Always show this panel (no device required)
        self._button.set_visible(True)


    def active(self, value: int):
        # Override: telemetry panel is always active (doesn't require a device)
        if value == -2:
            # Initial call, just show the button
            GLib.idle_add(self._button.set_visible, True)
            return
        # Keep panel functional regardless of device connection


    def prepare_ui(self):
        self.add_preferences_page("Telemetry")

        # --- Status group ---
        self.add_preferences_group("Status")

        self._add_row(BoxflatToggleButtonRow("Telemetry Mode"))
        self._current_row.add_buttons("Off", "Auto", "Manual")
        self._current_row.subscribe(self._on_mode_changed)
        self._mode_row = self._current_row

        self._game_label = BoxflatLabelRow("Active Game", value="None")
        self._add_row(self._game_label)

        self._rpm_label = BoxflatLabelRow("Current RPM", value="0")
        self._add_row(self._rpm_label)

        self._max_rpm_label = BoxflatLabelRow("Max RPM", value="0")
        self._add_row(self._max_rpm_label)

        # --- Game selection (visible in manual mode) ---
        self.add_preferences_group("Game Selection")
        self._game_group = self._current_group
        self._game_group.set_present(0)

        self._game_combo = BoxflatComboRow("Game")
        self._add_row(self._game_combo)
        self._game_combo.add_entries(*TELEMETRY_GAMES)

        # --- Settings ---
        self.add_preferences_group("Settings")

        self._add_row(BoxflatSliderRow("Poll Rate (Hz)", range_start=10, range_end=120, increment=10))
        self._current_row.add_marks(30, 60, 90)
        self._current_row.set_value(60)
        self._current_row.subscribe(self._on_poll_rate_changed)

        self._add_row(BoxflatToggleButtonRow("LED Targets"))
        self._current_row.add_buttons("Both", "Dash", "Wheel")
        self._current_row.subscribe(self._on_target_changed)

        # --- RPM Test ---
        self.add_preferences_group("RPM Test Simulator")
        self._current_group.set_description("Simulate RPM to test LED response on connected devices")

        self._test_max_rpm_slider = BoxflatSliderRow("Simulated Max RPM",
            range_start=1000, range_end=18000, increment=500)
        self._add_row(self._test_max_rpm_slider)
        self._test_max_rpm_slider.add_marks(4000, 8000, 12000, 16000)
        self._test_max_rpm_slider.set_value(8000)

        self._test_rpm_slider = BoxflatSliderRow("Simulated RPM",
            range_start=0, range_end=18000, increment=100)
        self._add_row(self._test_rpm_slider)
        self._test_rpm_slider.add_marks(2000, 4000, 6000, 8000, 10000, 12000, 14000, 16000)
        self._test_rpm_slider.subscribe(self._on_test_rpm_changed)

        self.add_preferences_group()
        self._add_row(BoxflatButtonRow("RPM Sweep Test", "Sweep", "Runs through full RPM range"))
        self._current_row.subscribe(self._start_sweep_test)

        self._add_row(BoxflatButtonRow("Stop Test / Clear LEDs", "Stop"))
        self._current_row.subscribe(self._stop_test)


    def _on_mode_changed(self, mode: int):
        """Handle telemetry mode change: 0=Off, 1=Auto, 2=Manual."""
        self._handler.stop()

        # Show game selection only in manual mode
        if self._game_group:
            self._game_group.set_present(mode == 2)

        if mode == 0:
            self._game_label.set_label("None")
            self._rpm_label.set_label("0")
            self._max_rpm_label.set_label("0")
            return

        # Read thresholds from dash config
        self._load_thresholds()

        if mode == 1:
            # Auto-detect
            self._handler.start(game_name=None)
        elif mode == 2:
            # Manual game selection
            game_idx = self._game_combo.get_value()
            if game_idx < len(TELEMETRY_GAMES):
                game = TELEMETRY_GAMES[game_idx]
                self._handler.start(game_name=game)


    def _load_thresholds(self):
        """Read RPM thresholds from the dash device configuration."""
        if self._cm is None:
            self._handler.set_thresholds(DEFAULT_THRESHOLDS, 0)
            return

        mode = self._cm.get_setting("dash-rpm-mode")
        if mode is None:
            mode = 0

        if mode == 0:
            # Percent mode - read timing array
            timings = self._cm.get_setting("dash-rpm-timings")
            if timings and len(timings) == MOZA_RPM_LEDS:
                self._handler.set_thresholds(list(timings), 0)
            else:
                self._handler.set_thresholds(DEFAULT_THRESHOLDS, 0)
        else:
            # Absolute RPM mode - read individual values
            thresholds = []
            for i in range(MOZA_RPM_LEDS):
                val = self._cm.get_setting(f"dash-rpm-value{i+1}")
                thresholds.append(val or 0)
            self._handler.set_thresholds(thresholds, 1)


    def _on_poll_rate_changed(self, hz: int):
        self._handler.set_poll_rate(hz)


    def _on_target_changed(self, target: int):
        """0=Both, 1=Dash only, 2=Wheel only."""
        dash = target != 2
        wheel = target != 1
        self._handler.set_targets(dash=dash, wheel=wheel)


    def _on_rpm_update(self, rpm: float, max_rpm: float, bitmask: int):
        """Called from telemetry handler thread - must use GLib.idle_add."""
        rpm_str = str(int(rpm))
        max_rpm_str = str(int(max_rpm))
        if self._rpm_label:
            self._rpm_label.set_label(rpm_str)
        if self._max_rpm_label:
            self._max_rpm_label.set_label(max_rpm_str)


    def _on_game_detected(self, game_name: str):
        if self._game_label:
            self._game_label.set_label(game_name)


    def _on_game_lost(self):
        if self._game_label:
            self._game_label.set_label("None")
        if self._rpm_label:
            self._rpm_label.set_label("0")
        if self._max_rpm_label:
            self._max_rpm_label.set_label("0")


    def _on_test_rpm_changed(self, rpm: int):
        """Send test RPM to the wheel LEDs."""
        max_rpm = self._test_max_rpm_slider.get_value() if self._test_max_rpm_slider else 8000
        self._load_thresholds()
        self._handler.send_test_rpm(float(rpm), float(max_rpm))


    def _start_sweep_test(self, *args):
        Thread(daemon=True, target=self._sweep_test).start()


    def _stop_test(self, *args):
        """Stop any running test and restore device modes."""
        self._handler.stop_test()


    def _sweep_test(self):
        """Run a smooth RPM sweep from 0 to max and back."""
        max_rpm = self._test_max_rpm_slider.get_value() if self._test_max_rpm_slider else 8000
        self._load_thresholds()

        steps = 50
        delay = 0.05  # 50ms per step

        # Sweep up
        for i in range(steps + 1):
            rpm = (i / steps) * max_rpm
            self._handler.send_test_rpm(rpm, float(max_rpm))
            if self._test_rpm_slider:
                self._test_rpm_slider.set_value(int(rpm))
            time.sleep(delay)

        time.sleep(0.3)

        # Sweep down
        for i in range(steps, -1, -1):
            rpm = (i / steps) * max_rpm
            self._handler.send_test_rpm(rpm, float(max_rpm))
            if self._test_rpm_slider:
                self._test_rpm_slider.set_value(int(rpm))
            time.sleep(delay)

        # Clear and restore device modes
        self._handler.stop_test()


    def shutdown(self, *args):
        self._handler.stop()
        super().shutdown()
