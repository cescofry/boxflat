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

        self._thresholds: list[int] = list(DEFAULT_THRESHOLDS)
        self._mode = 0  # 0 = percent, 1 = absolute RPM
        self._last_bitmask = -1  # force first send

        self._send_to_dash = True
        self._send_to_wheel = True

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

        # Clear LEDs
        self._send_bitmask(0)
        self._last_bitmask = -1

        if self._active_reader:
            self._active_reader.close()
            self._active_reader = None

    def send_test_rpm(self, rpm: float, max_rpm: float):
        """Send a test RPM value to the wheel LEDs (for the test slider)."""
        bitmask = self._rpm_to_bitmask(rpm, max_rpm)
        self._send_bitmask(bitmask)
        self._dispatch("rpm-update", rpm, max_rpm, bitmask)

    def _poll_loop(self, game_name: str = None):
        """Main telemetry polling loop."""
        # Find the right reader
        if game_name:
            self._active_reader = self._find_reader_by_name(game_name)
        else:
            self._active_reader = self._detect_game()

        if self._active_reader:
            self._dispatch("game-detected", self._active_reader.name)

        retry_interval = 2.0  # seconds between auto-detect retries
        last_detect_time = 0.0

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

                if bitmask != self._last_bitmask:
                    self._send_bitmask(bitmask)
                    self._last_bitmask = bitmask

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
        """Send the LED bitmask to dash and/or wheel."""
        if self._cm is None:
            return

        if self._send_to_dash:
            try:
                self._cm.set_setting(bitmask, "dash-send-telemetry")
            except Exception:
                pass

        if self._send_to_wheel:
            try:
                self._cm.set_setting(
                    [bitmask & 255, bitmask >> 8],
                    "wheel-send-rpm-telemetry"
                )
            except Exception:
                pass
