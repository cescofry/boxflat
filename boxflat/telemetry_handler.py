# Copyright (c) 2025, Tomasz Pakuła Using Arch BTW
# RPM telemetry handler - reads RPM from games and sends LED bitmasks to Moza devices

import time
from threading import Thread, Event
from .subscription import EventDispatcher
from .telemetry_reader import TelemetryReader, get_all_readers


MOZA_RPM_LEDS = 10

# Default RPM thresholds (percent mode)
DEFAULT_THRESHOLDS = [65, 69, 72, 75, 78, 80, 83, 85, 88, 91]


class TelemetryHandler(EventDispatcher):
    """Reads RPM telemetry from racing games and drives Moza wheel/dash LEDs.

    Events:
        rpm-update: (rpm: float, max_rpm: float, bitmask: int) - fired on each poll cycle
        game-detected: (game_name: str) - fired when a game's shared memory is found
        game-lost: () - fired when active game's shared memory disappears
    """

    def __init__(self, connection_manager):
        super().__init__()
        self._cm = connection_manager
        self._running = Event()
        self._thread: Thread = None

        self._active_reader: TelemetryReader = None
        self._poll_interval = 1.0 / 60.0  # 60Hz default
        self._send_interval = 0.1  # Send to device every 100ms (10Hz)

        self._thresholds: list[int] = list(DEFAULT_THRESHOLDS)
        self._mode = 0  # 0 = percent, 1 = absolute RPM
        self._last_bitmask = -1  # force first send

        self._send_to_dash = True
        self._send_to_wheel = True

        # Saved device modes to restore on stop
        self._saved_dash_mode = None
        self._saved_wheel_mode = None
        self._saved_wheel_old_mode = None
        self._devices_prepared = False

        # Test mode keepalive
        self._test_bitmask = 0
        self._test_keepalive = Event()
        self._test_thread: Thread = None

        self._register_events("rpm-update", "game-detected", "game-lost")

    @property
    def is_running(self) -> bool:
        return self._running.is_set()

    @property
    def active_game(self) -> str:
        if self._active_reader:
            return self._active_reader.name
        return ""

    def set_poll_rate(self, hz: int):
        hz = max(1, min(hz, 240))
        self._poll_interval = 1.0 / hz

    def set_thresholds(self, thresholds: list[int], mode: int = 0):
        """Set RPM thresholds. mode: 0=percent, 1=absolute RPM."""
        if len(thresholds) == MOZA_RPM_LEDS:
            self._thresholds = list(thresholds)
        self._mode = mode

    def set_targets(self, dash: bool = True, wheel: bool = True):
        self._send_to_dash = dash
        self._send_to_wheel = wheel

    def start(self, game_name: str = None):
        """Start telemetry polling.

        Args:
            game_name: Specific game to connect to, or None for auto-detect.
        """
        if self._running.is_set():
            return

        self._running.set()
        self._last_bitmask = -1
        self._thread = Thread(
            daemon=True,
            target=self._poll_loop,
            args=[game_name]
        )
        self._thread.start()

    def stop(self):
        """Stop telemetry polling and clear LEDs."""
        if not self._running.is_set():
            return

        self._running.clear()
        if self._thread:
            self._thread.join(timeout=2)
            self._thread = None

        # Clear LEDs and restore device modes
        self._send_bitmask(0)
        self._restore_device_modes()
        self._last_bitmask = -1
        self._devices_prepared = False

        if self._active_reader:
            self._active_reader.close()
            self._active_reader = None

    def send_test_rpm(self, rpm: float, max_rpm: float):
        """Send a test RPM value to the wheel LEDs (for the test slider)."""
        if not self._devices_prepared:
            self._prepare_devices()
            self._start_test_keepalive()
        bitmask = self._rpm_to_bitmask(rpm, max_rpm)
        self._test_bitmask = bitmask
        self._send_bitmask(bitmask)
        self._dispatch("rpm-update", rpm, max_rpm, bitmask)

    def stop_test(self):
        """Stop test mode and restore device modes."""
        self._stop_test_keepalive()
        self._send_bitmask(0)
        self._restore_device_modes()
        self._devices_prepared = False

    def _start_test_keepalive(self):
        """Start a thread that periodically resends the test bitmask to prevent device timeout."""
        if self._test_keepalive.is_set():
            return
        self._test_keepalive.set()
        self._test_thread = Thread(daemon=True, target=self._test_keepalive_loop)
        self._test_thread.start()

    def _stop_test_keepalive(self):
        """Stop the test keepalive thread."""
        self._test_keepalive.clear()
        if self._test_thread:
            self._test_thread.join(timeout=2)
            self._test_thread = None

    def _test_keepalive_loop(self):
        """Resend the current test bitmask every 200ms to keep the device in telemetry mode."""
        while self._test_keepalive.is_set():
            self._send_bitmask(self._test_bitmask)
            time.sleep(0.2)

    def _prepare_devices(self):
        """Set wheel/dash to telemetry mode so they accept bitmask commands."""
        if self._cm is None or self._devices_prepared:
            return

        self._devices_prepared = True

        if self._send_to_dash:
            try:
                # Save current mode, then set to telemetry (1)
                self._saved_dash_mode = self._cm.get_setting(
                    "dash-rpm-indicator-mode", exclusive=True)
                self._cm.set_setting(1, "dash-rpm-indicator-mode", exclusive=True)
            except Exception:
                pass

        if self._send_to_wheel:
            # Try new wheel protocol
            try:
                self._saved_wheel_mode = self._cm.get_setting(
                    "wheel-telemetry-mode", exclusive=True)
                if self._saved_wheel_mode is not None:
                    self._cm.set_setting(1, "wheel-telemetry-mode", exclusive=True)
            except Exception:
                pass

            # Try old wheel protocol
            try:
                self._saved_wheel_old_mode = self._cm.get_setting(
                    "wheel-rpm-indicator-mode", exclusive=True)
                if self._saved_wheel_old_mode is not None:
                    self._cm.set_setting(1, "wheel-rpm-indicator-mode", exclusive=True)
            except Exception:
                pass

    def _restore_device_modes(self):
        """Restore original device modes after telemetry stops."""
        if self._cm is None:
            return

        if self._saved_dash_mode is not None:
            try:
                self._cm.set_setting(
                    self._saved_dash_mode, "dash-rpm-indicator-mode", exclusive=True)
            except Exception:
                pass
            self._saved_dash_mode = None

        if self._saved_wheel_mode is not None:
            try:
                self._cm.set_setting(
                    self._saved_wheel_mode, "wheel-telemetry-mode", exclusive=True)
            except Exception:
                pass
            self._saved_wheel_mode = None

        if self._saved_wheel_old_mode is not None:
            try:
                self._cm.set_setting(
                    self._saved_wheel_old_mode, "wheel-rpm-indicator-mode", exclusive=True)
            except Exception:
                pass
            self._saved_wheel_old_mode = None

    def _poll_loop(self, game_name: str = None):
        """Main telemetry polling loop."""
        # Prepare devices (set telemetry mode)
        self._prepare_devices()

        # Find the right reader
        if game_name:
            self._active_reader = self._find_reader_by_name(game_name)
        else:
            self._active_reader = self._detect_game()

        if self._active_reader:
            self._dispatch("game-detected", self._active_reader.name)

        retry_interval = 2.0  # seconds between auto-detect retries
        last_detect_time = 0.0
        last_send_time = 0.0

        while self._running.is_set():
            if self._active_reader is None:
                # Auto-detect mode: periodically scan for games
                now = time.monotonic()
                if now - last_detect_time >= retry_interval:
                    last_detect_time = now
                    self._active_reader = self._detect_game()
                    if self._active_reader:
                        self._dispatch("game-detected", self._active_reader.name)

                time.sleep(0.5)
                continue

            try:
                rpm, max_rpm = self._active_reader.read_rpm()
                bitmask = self._rpm_to_bitmask(rpm, max_rpm)

                now = time.monotonic()
                # Send immediately on change, or periodically to keep device alive
                if bitmask != self._last_bitmask or (now - last_send_time) >= self._send_interval:
                    self._send_bitmask(bitmask)
                    self._last_bitmask = bitmask
                    last_send_time = now

                self._dispatch("rpm-update", rpm, max_rpm, bitmask)

            except Exception:
                # Shared memory may have disappeared (game exited)
                self._active_reader.close()
                self._active_reader = None
                self._send_bitmask(0)
                self._last_bitmask = -1
                self._dispatch("game-lost")

            time.sleep(self._poll_interval)

        # Cleanup
        if self._active_reader:
            self._active_reader.close()
            self._active_reader = None

    def _detect_game(self) -> TelemetryReader | None:
        """Scan shared memory files to find an active game."""
        for reader in get_all_readers():
            if reader.is_available():
                if reader.open():
                    return reader
        return None

    def _find_reader_by_name(self, name: str) -> TelemetryReader | None:
        """Find and open a reader by game name."""
        for reader in get_all_readers():
            if reader.name.lower().startswith(name.lower()):
                if reader.open():
                    return reader
                # Try waiting for it to become available
                for _ in range(10):
                    time.sleep(0.5)
                    if reader.is_available() and reader.open():
                        return reader
        return None

    def _rpm_to_bitmask(self, rpm: float, max_rpm: float) -> int:
        """Convert RPM value to a 10-bit LED bitmask using configured thresholds.

        In percent mode (mode=0): each threshold is a percentage of max_rpm.
        In absolute mode (mode=1): each threshold is an absolute RPM value.
        """
        bitmask = 0

        if self._mode == 0:
            # Percent mode
            if max_rpm <= 0:
                return 0
            percent = (rpm / max_rpm) * 100.0
            for i in range(MOZA_RPM_LEDS):
                if percent >= self._thresholds[i]:
                    bitmask |= (1 << i)
        else:
            # Absolute RPM mode
            for i in range(MOZA_RPM_LEDS):
                if rpm >= self._thresholds[i]:
                    bitmask |= (1 << i)

        return bitmask

    def _send_bitmask(self, bitmask: int):
        """Send the LED bitmask to dash and/or wheel.

        Sends to all supported protocols (old wheel, new wheel, dash).
        """
        if self._cm is None:
            return

        if self._send_to_dash:
            try:
                self._cm.set_setting(bitmask, "dash-send-telemetry")
            except Exception:
                pass

        if self._send_to_wheel:
            # New wheel protocol (2-byte bitmask)
            try:
                self._cm.set_setting(
                    [bitmask & 255, bitmask >> 8],
                    "wheel-send-rpm-telemetry"
                )
            except Exception:
                pass

            # Old wheel protocol (int bitmask)
            try:
                self._cm.set_setting(bitmask, "wheel-old-send-telemetry")
            except Exception:
                pass
