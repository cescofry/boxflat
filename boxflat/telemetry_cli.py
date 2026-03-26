#!/usr/bin/env python3
# Copyright (c) 2025, Tomasz Pakuła Using Arch BTW
# Standalone RPM telemetry sender for Moza wheels (no GUI required)

import argparse
import signal
import sys
import time
import os

from boxflat.telemetry_handler import TelemetryHandler, MOZA_RPM_LEDS, DEFAULT_THRESHOLDS
from boxflat.telemetry_reader import ALL_READERS
from boxflat.connection_manager import MozaConnectionManager


GAME_NAMES = {cls().name.lower().split("/")[0].split("(")[0].strip(): cls().name for cls in ALL_READERS}


def parse_args():
    parser = argparse.ArgumentParser(
        description="Send RPM telemetry from racing games to Moza wheel/dash LEDs"
    )
    parser.add_argument(
        "--serial-data",
        type=str,
        required=True,
        help="Path to serial.yml protocol definition file"
    )
    parser.add_argument(
        "--game",
        type=str,
        default=None,
        choices=list(GAME_NAMES.keys()),
        help="Game to read telemetry from (auto-detect if not specified)"
    )
    parser.add_argument(
        "--rate",
        type=int,
        default=60,
        help="Poll rate in Hz (default: 60)"
    )
    parser.add_argument(
        "--thresholds",
        type=str,
        default=None,
        help="Comma-separated 10 threshold values (default: 65,69,72,75,78,80,83,85,88,91)"
    )
    parser.add_argument(
        "--mode",
        choices=["percent", "rpm"],
        default="percent",
        help="Threshold mode: percent of max RPM or absolute RPM values"
    )
    parser.add_argument(
        "--target",
        choices=["both", "dash", "wheel"],
        default="both",
        help="Which device to send LED data to (default: both)"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Don't connect to actual devices"
    )
    parser.add_argument(
        "--test",
        type=int,
        default=None,
        metavar="RPM",
        help="Send a single test RPM value and exit"
    )
    parser.add_argument(
        "--test-max-rpm",
        type=int,
        default=8000,
        help="Max RPM for test mode (default: 8000)"
    )
    return parser.parse_args()


def main():
    args = parse_args()

    # Parse thresholds
    if args.thresholds:
        try:
            thresholds = [int(x.strip()) for x in args.thresholds.split(",")]
            if len(thresholds) != MOZA_RPM_LEDS:
                print(f"Error: Expected {MOZA_RPM_LEDS} threshold values, got {len(thresholds)}")
                sys.exit(1)
        except ValueError:
            print("Error: Thresholds must be comma-separated integers")
            sys.exit(1)
    else:
        thresholds = list(DEFAULT_THRESHOLDS)

    mode = 0 if args.mode == "percent" else 1

    # Create connection manager
    if not os.path.exists(args.serial_data):
        print(f"Error: Serial data file not found: {args.serial_data}")
        sys.exit(1)

    cm = MozaConnectionManager(args.serial_data, dry_run=args.dry_run)

    if not args.dry_run:
        cm.device_discovery()
        cm.set_write_active()
        time.sleep(1)  # Wait for device connections

    # Create handler
    handler = TelemetryHandler(cm)
    handler.set_thresholds(thresholds, mode)
    handler.set_poll_rate(args.rate)

    dash = args.target != "wheel"
    wheel = args.target != "dash"
    handler.set_targets(dash=dash, wheel=wheel)

    # Subscribe to events for console output
    last_print_time = [0.0]

    def on_rpm_update(rpm, max_rpm, bitmask):
        now = time.monotonic()
        if now - last_print_time[0] >= 0.5:  # Print at most 2x/second
            last_print_time[0] = now
            bar = "".join("█" if bitmask & (1 << i) else "░" for i in range(MOZA_RPM_LEDS))
            print(f"\rRPM: {int(rpm):>6} / {int(max_rpm):>6}  [{bar}]  ", end="", flush=True)

    def on_game_detected(name):
        print(f"\nGame detected: {name}")

    def on_game_lost():
        print("\nGame disconnected, waiting for game...")

    handler.subscribe("rpm-update", on_rpm_update)
    handler.subscribe("game-detected", on_game_detected)
    handler.subscribe("game-lost", on_game_lost)

    # Test mode: send a single RPM value and exit
    if args.test is not None:
        print(f"Sending test RPM: {args.test} (max: {args.test_max_rpm})")
        handler.send_test_rpm(float(args.test), float(args.test_max_rpm))
        time.sleep(0.5)
        print("Done.")
        cm.shutdown()
        return

    # Normal mode: start polling
    game_name = GAME_NAMES.get(args.game) if args.game else None
    if game_name:
        print(f"Starting telemetry for {game_name}...")
    else:
        print("Starting telemetry in auto-detect mode...")

    print(f"Thresholds ({args.mode}): {thresholds}")
    print(f"Poll rate: {args.rate}Hz, Target: {args.target}")
    print("Press Ctrl+C to stop.\n")

    handler.start(game_name=game_name)

    # Wait for SIGINT
    shutdown = [False]

    def signal_handler(sig, frame):
        if not shutdown[0]:
            shutdown[0] = True
            print("\n\nStopping telemetry...")
            handler.stop()
            cm.shutdown()
            sys.exit(0)

    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)

    # Keep main thread alive
    while not shutdown[0]:
        time.sleep(1)


if __name__ == "__main__":
    main()
