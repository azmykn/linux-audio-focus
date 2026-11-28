#!/usr/bin/python3
"""
Linux Audio Focus Manager (MPRIS).

An event-driven Linux background utility that provides mobile-grade Audio Focus.
When an incoming audio or voice note plays (e.g. WhatsApp Web in Chrome), competing
media players (e.g. YouTube in Firefox, VLC, Spotify) are automatically paused,
and instantly resumed when the voice note ends.

Author: Mohamed Azmy (mask.azmy@gmail.com)
Repository: https://github.com/azmykn/linux-audio-focus
License: MIT
"""

import sys
import signal
import logging
import argparse
import subprocess
from gi.repository import Gio, GLib

logging.basicConfig(
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
    level=logging.INFO
)
logger = logging.getLogger("linux-audio-focus")


def send_notification(title: str, message: str):
    """Display a native desktop notification if available."""
    try:
        subprocess.run(
            ["notify-send", "-i", "linux-audio-focus", "-a", "Linux Audio Focus", title, message],
            capture_output=True,
            check=False
        )
    except Exception:
        pass


def is_service_active() -> bool:
    """Check if the systemd user service is currently running."""
    try:
        res = subprocess.run(
            ["systemctl", "--user", "is-active", "linux-audio-focus.service"],
            capture_output=True,
            text=True,
            check=False
        )
        return res.stdout.strip() == "active"
    except Exception:
        return False


class AudioFocusManager:
    def __init__(self, bus: Gio.DBusConnection):
        self.bus = bus
        self.interrupter_sender = None
        self.paused_players = []

    def get_name_owner(self, service: str):
        """Retrieve the unique bus name (:1.x) owning a well-known service name."""
        try:
            res = self.bus.call_sync(
                "org.freedesktop.DBus",
                "/org/freedesktop/DBus",
                "org.freedesktop.DBus",
                "GetNameOwner",
                GLib.Variant("(s)", (service,)),
                GLib.VariantType("(s)"),
                Gio.DBusCallFlags.NONE,
                300,
                None
            )
            return res[0]
        except Exception:
            return None

    def get_player_property(self, service: str, prop: str):
        """Fetch an MPRIS Player interface property string value."""
        try:
            val = self.bus.call_sync(
                service,
                "/org/mpris/MediaPlayer2",
                "org.freedesktop.DBus.Properties",
                "Get",
                GLib.Variant("(ss)", ("org.mpris.MediaPlayer2.Player", prop)),
                GLib.VariantType("(v)"),
                Gio.DBusCallFlags.NONE,
                300,
                None
            )
            inner = val[0]
            if hasattr(inner, "get_string"):
                return inner.get_string()
            return str(inner)
        except Exception:
            return None

    def call_player_method(self, service: str, method: str):
        """Call an MPRIS method (Play, Pause, PlayPause, etc.)."""
        try:
            self.bus.call_sync(
                service,
                "/org/mpris/MediaPlayer2",
                "org.mpris.MediaPlayer2.Player",
                method,
                None,
                None,
                Gio.DBusCallFlags.NONE,
                300,
                None
            )
            logger.debug(f"Called {method} on {service}")
        except Exception as err:
            logger.debug(f"Failed to call {method} on {service}: {err}")

    def get_all_mpris_players(self):
        """List all registered MPRIS media players on the session bus."""
        try:
            res = self.bus.call_sync(
                "org.freedesktop.DBus",
                "/org/freedesktop/DBus",
                "org.freedesktop.DBus",
                "ListNames",
                None,
                GLib.VariantType("(as)"),
                Gio.DBusCallFlags.NONE,
                -1,
                None
            )
            return [name for name in res[0] if name.startswith("org.mpris.MediaPlayer2.")]
        except Exception:
            return []

    def resume_paused_players(self):
        """Resume all players that were paused during the current interruption."""
        if not self.paused_players:
            self.interrupter_sender = None
            return

        all_players = self.get_all_mpris_players()
        for player in self.paused_players:
            if player in all_players:
                logger.info(f"Resuming player: {player}")
                self.call_player_method(player, "Play")

        self.paused_players.clear()
        self.interrupter_sender = None

    def on_properties_changed(self, sender_name: str, parameters):
        """Handle MPRIS PropertiesChanged signals."""
        changed_props = parameters[1]
        if "PlaybackStatus" not in changed_props:
            return

        val = changed_props["PlaybackStatus"]
        status = val.get_string() if hasattr(val, "get_string") else str(val)
        active_sender = sender_name

        logger.debug(f"Signal received from {active_sender}: status={status}")

        # Case 1: A player enters 'Playing' state
        if status == "Playing":
            if active_sender == self.interrupter_sender:
                return

            players = self.get_all_mpris_players()
            newly_paused = []

            for player in players:
                owner = self.get_name_owner(player)
                if owner and owner != active_sender:
                    st = self.get_player_property(player, "PlaybackStatus")
                    if st == "Playing":
                        logger.info(f"Pausing competing player: {player}")
                        self.call_player_method(player, "Pause")
                        if player not in self.paused_players:
                            newly_paused.append(player)

            if newly_paused:
                self.interrupter_sender = active_sender
                self.paused_players.extend(newly_paused)

        # Case 2: The interrupting player stops or pauses
        elif status in ("Paused", "Stopped"):
            if active_sender == self.interrupter_sender:
                logger.info(f"Interrupter {active_sender} stopped/paused. Resuming...")
                self.resume_paused_players()

    def on_name_owner_changed(self, parameters):
        """Handle disconnects when an application exits or crashes."""
        name, old_owner, new_owner = parameters
        if self.interrupter_sender and (name == self.interrupter_sender or old_owner == self.interrupter_sender) and not new_owner:
            logger.info(f"Interrupter {self.interrupter_sender} disconnected from bus. Resuming...")
            self.resume_paused_players()


def main():
    parser = argparse.ArgumentParser(description="Linux Audio Focus Manager (MPRIS)")
    parser.add_argument("-v", "--verbose", action="store_true", help="Enable verbose debug logging")
    parser.add_argument("-f", "--foreground", action="store_true", help="Run directly in the foreground (daemon loop)")
    parser.add_argument("-s", "--status", action="store_true", help="Check service status and print active players")
    args = parser.parse_args()

    if args.verbose:
        logger.setLevel(logging.DEBUG)

    # If launched from GUI / Desktop launcher or run without flags:
    if not args.foreground and not args.verbose:
        if is_service_active():
            print("[INFO] Linux Audio Focus is already active and running in the background.")
            send_notification(
                "Linux Audio Focus is Active",
                "Background service is active and protecting your playback."
            )
            sys.exit(0)
        else:
            # Service not active, start it via systemctl
            print("[INFO] Starting Linux Audio Focus service...")
            subprocess.run(["systemctl", "--user", "start", "linux-audio-focus.service"], check=False)
            send_notification(
                "Linux Audio Focus Started",
                "Service has been started and is running in the background."
            )
            sys.exit(0)

    # Foreground daemon loop:
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    manager = AudioFocusManager(bus)

    # D-Bus Signal Callback for PropertiesChanged
    def signal_handler(conn, sender, path, iface, signal_name, params, user_data):
        if iface == "org.freedesktop.DBus.Properties" and signal_name == "PropertiesChanged":
            manager.on_properties_changed(sender, params)

    # D-Bus Signal Callback for NameOwnerChanged
    def owner_changed_handler(conn, sender, path, iface, signal_name, params, user_data):
        manager.on_name_owner_changed(params)

    bus.signal_subscribe(
        None,
        "org.freedesktop.DBus.Properties",
        "PropertiesChanged",
        "/org/mpris/MediaPlayer2",
        None,
        Gio.DBusSignalFlags.NONE,
        signal_handler,
        None
    )

    bus.signal_subscribe(
        "org.freedesktop.DBus",
        "org.freedesktop.DBus",
        "NameOwnerChanged",
        "/org/freedesktop/DBus",
        None,
        Gio.DBusSignalFlags.NONE,
        owner_changed_handler,
        None
    )

    loop = GLib.MainLoop()

    def exit_gracefully(sig, frame):
        logger.info("Terminating Linux Audio Focus Manager...")
        loop.quit()

    signal.signal(signal.SIGINT, exit_gracefully)
    signal.signal(signal.SIGTERM, exit_gracefully)

    logger.info("Linux Audio Focus Manager started successfully.")
    loop.run()


if __name__ == "__main__":
    main()
