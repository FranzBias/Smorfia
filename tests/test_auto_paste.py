import os
import subprocess
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import smorfia

VERSION = SimpleNamespace(stdout=b"wl-clipboard 2.3.0\n")
DATA_CONTROL = SimpleNamespace(stdout=b"interface: 'ext_data_control_manager_v1'")


class DetectionTests(unittest.TestCase):
    def test_only_x11_uses_xdotool(self):
        with patch.dict(os.environ, {"XDG_SESSION_TYPE": " Xorg ", "XDG_CURRENT_DESKTOP": "KDE"}), \
             patch.object(smorfia.shutil, "which", return_value="/bin/xdotool") as which:
            self.assertEqual(smorfia.detect_auto_paste_support(), ("/bin/xdotool", None))
            which.assert_called_once_with("xdotool")

    def test_other_sessions_stay_clipboard_only(self):
        for session in ({}, {"XDG_SESSION_TYPE": "wayland", "XDG_CURRENT_DESKTOP": "GNOME"}):
            with self.subTest(session=session), patch.dict(os.environ, session, clear=True), \
                 patch.object(smorfia.shutil, "which") as which:
                self.assertEqual(smorfia.detect_auto_paste_support(), (None, None))
                which.assert_not_called()

    def test_plasma_probes_the_daemon_without_sending_input(self):
        env = {"XDG_SESSION_TYPE": "wayland", "XDG_CURRENT_DESKTOP": "KDE:Other"}
        with patch.dict(os.environ, env), patch.object(smorfia, "plasma_call"), \
             patch.object(smorfia.shutil, "which", side_effect=lambda name: "/bin/" + name), \
             patch.object(smorfia, "run_paste_tool", side_effect=[VERSION, DATA_CONTROL, None]) as run:
            xdotool, backend = smorfia.detect_auto_paste_support()
            self.assertIsNone(xdotool)
            self.assertIsNone(backend.unavailable_reason)
            self.assertEqual(run.call_args_list, [
                call(["/bin/wl-paste", "--version"], capture=True),
                call(["/bin/wayland-info"], capture=True),
                call(["/bin/ydotool", "debug"]),
            ])

    def test_missing_klipper_disables_injection(self):
        with patch.object(smorfia, "plasma_call", side_effect=smorfia.GLib.Error("no service")), \
             patch.object(smorfia, "run_paste_tool") as run:
            backend = smorfia.PlasmaWaylandPaste()
            self.assertFalse(backend.copy("🙂"))
            self.assertEqual(backend.unavailable_reason, "status.autopaste.no_klipper")
            run.assert_not_called()

    def test_missing_tools_do_not_disable_klipper_copy(self):
        with patch.object(smorfia, "plasma_call") as dbus, \
             patch.object(smorfia.shutil, "which", return_value=None):
            backend = smorfia.PlasmaWaylandPaste()
            self.assertEqual(backend.unavailable_reason, "status.autopaste.missing_tools")
            self.assertTrue(backend.copy("🙂"))
            self.assertEqual(dbus.call_args.args[4].unpack(), ("🙂",))

    def test_old_wl_clipboard_and_unreachable_daemon_are_unavailable(self):
        for version, reason in ((b"2.2.1", "missing_tools"), (b"2.3.0", "no_daemon")):
            responses = [SimpleNamespace(stdout=b"wl-clipboard " + version), DATA_CONTROL, OSError("daemon unreachable")]
            with self.subTest(version=version), patch.object(smorfia, "plasma_call"), \
                 patch.object(smorfia.shutil, "which", side_effect=lambda name: "/bin/" + name), \
                 patch.object(smorfia, "run_paste_tool", side_effect=responses):
                backend = smorfia.PlasmaWaylandPaste()
                self.assertEqual(backend.unavailable_reason, f"status.autopaste.{reason}")

    def test_no_data_control_disables_injection(self):
        with patch.object(smorfia, "plasma_call"), \
             patch.object(smorfia.shutil, "which", side_effect=lambda name: "/bin/" + name), \
             patch.object(smorfia, "run_paste_tool", side_effect=[VERSION, SimpleNamespace(stdout=b"wl_seat")]) as run:
            backend = smorfia.PlasmaWaylandPaste()
            self.assertEqual(backend.unavailable_reason, "status.autopaste.no_data_control")
            self.assertEqual(run.call_count, 2)


class PasteTests(unittest.TestCase):
    emoji = "👩🏽‍💻❤️"

    def setUp(self):
        with patch.object(smorfia, "plasma_call"), \
             patch.object(smorfia.shutil, "which", side_effect=lambda name: "/bin/" + name), \
             patch.object(smorfia, "run_paste_tool", side_effect=[VERSION, DATA_CONTROL, None]):
            self.backend = smorfia.PlasmaWaylandPaste()
        self.expected = SimpleNamespace(stdout=self.emoji.encode("utf-8"))

    def test_both_selections_match_and_screen_is_unlocked(self):
        with patch.object(smorfia, "plasma_call", return_value=smorfia.GLib.Variant("(b)", (False,))), \
             patch.object(smorfia, "run_paste_tool", return_value=self.expected) as run:
            self.backend.paste_if_unchanged(self.emoji)
            command = ["/bin/wl-paste", "--no-newline", "--type", "text"]
            self.assertEqual(run.call_args_list, [
                call(command, capture=True), call(command + ["--primary"], capture=True),
                call(["/bin/ydotool", "key", "42:1", "110:1", "110:0", "42:0"]),
            ])

    def test_changed_or_unreadable_selections_never_paste(self):
        changed = SimpleNamespace(stdout=b"other")
        timeout = subprocess.TimeoutExpired("wl-paste", 0.5)
        for reads in ([changed], [self.expected, changed], [timeout]):
            with self.subTest(reads=reads), patch.object(smorfia, "plasma_call") as dbus, \
                 patch.object(smorfia, "run_paste_tool", side_effect=reads) as run:
                self.backend.paste_if_unchanged(self.emoji)
                self.assertTrue(all(args.args[0][0] == "/bin/wl-paste" for args in run.call_args_list))
                dbus.assert_not_called()

    def test_locked_or_unknown_screen_state_never_pastes(self):
        states = [smorfia.GLib.Variant("(b)", (True,)), smorfia.GLib.Error("screen state unavailable")]
        for state in states:
            with self.subTest(state=state), patch.object(smorfia, "plasma_call", side_effect=[state]), \
                 patch.object(smorfia, "run_paste_tool", return_value=self.expected) as run:
                self.backend.paste_if_unchanged(self.emoji)
                self.assertEqual(run.call_count, 2)

    def test_disabled_or_unfocused_copies_without_scheduling(self):
        for enabled, active in ((False, True), (True, False)):
            with self.subTest(enabled=enabled, active=active):
                picker = self.picker(enabled=enabled, active=active)
                with patch.object(smorfia.GLib, "timeout_add") as schedule:
                    smorfia.Smorfia.finalize_and_paste(picker, {"char": self.emoji})
                picker.plasma_paste.copy.assert_called_once_with(self.emoji)
                picker.close_app.assert_called_once()
                schedule.assert_not_called()

    def test_failed_klipper_write_falls_back_to_gtk_without_scheduling(self):
        picker = self.picker()
        picker.plasma_paste.copy = self.backend.copy
        with patch.object(smorfia, "plasma_call", side_effect=smorfia.GLib.Error("write failed")), \
             patch.object(smorfia, "copy_wayland_clipboard", return_value=False), \
             patch.object(smorfia.Gtk, "Clipboard") as clipboard, \
             patch.object(smorfia.GLib, "timeout_add") as schedule:
            smorfia.Smorfia.finalize_and_paste(picker, {"char": self.emoji})
        clipboard.get.return_value.set_text.assert_called_once_with(self.emoji, -1)
        clipboard.get.return_value.store.assert_called_once()
        picker.show_message.assert_called_once()
        picker.close_app.assert_called_once()
        schedule.assert_not_called()

    def test_wl_copy_uses_stdin_and_avoids_injection(self):
        picker = self.picker()
        picker.plasma_paste.copy.return_value = False
        with patch.object(smorfia.shutil, "which", return_value="/bin/wl-copy"), \
             patch.object(smorfia, "run_paste_tool") as run, \
             patch.object(smorfia.GLib, "timeout_add") as schedule:
            smorfia.Smorfia.finalize_and_paste(picker, {"char": self.emoji})
        run.assert_called_once_with(["/bin/wl-copy", "--type", "text/plain;charset=utf-8"], input_bytes=self.emoji.encode("utf-8"))
        picker.show_message.assert_not_called()
        picker.close_app.assert_called_once()
        schedule.assert_not_called()

    def test_picker_hides_before_scheduling_one_paste(self):
        picker = self.picker()
        with patch.object(smorfia.GLib, "timeout_add", side_effect=lambda *_: picker.hide.assert_called_once()) as schedule:
            smorfia.Smorfia.finalize_and_paste(picker, {"char": self.emoji})
        schedule.assert_called_once_with(smorfia.WAYLAND_PASTE_DELAY_MS, picker.finish_plasma_paste, self.emoji)
        picker.close_app.assert_not_called()
        self.assertEqual(smorfia.Smorfia.finish_plasma_paste(picker, self.emoji), smorfia.GLib.SOURCE_REMOVE)
        picker.plasma_paste.paste_if_unchanged.assert_called_once_with(self.emoji)
        picker.close_app.assert_called_once()

    def test_x11_activation_and_injection(self):
        picker = self.picker()
        picker.plasma_paste = None
        picker.wayland_session = False
        picker.xdotool, picker.target_window = "/bin/xdotool", "1234"
        with patch.object(smorfia.Gtk, "Clipboard"), patch.object(smorfia.subprocess, "run") as run, \
             patch.object(smorfia.subprocess, "Popen") as spawn:
            smorfia.Smorfia.finalize_and_paste(picker, {"char": self.emoji})
        run.assert_called_once_with(["/bin/xdotool", "windowactivate", "--sync", "1234"], check=True, timeout=2)
        self.assertEqual(spawn.call_args.args[0], ["/bin/xdotool", "key", "--clearmodifiers", "Shift+Insert"])
        picker.close_app.assert_called_once()

    def test_failed_x11_activation_never_injects_into_another_window(self):
        picker = self.picker()
        picker.wayland_session = False
        picker.plasma_paste = None
        picker.xdotool, picker.target_window = "/bin/xdotool", "1234"
        failed = subprocess.CalledProcessError(1, ["/bin/xdotool", "windowactivate"])
        with patch.object(smorfia.Gtk, "Clipboard"), \
             patch.object(smorfia.subprocess, "run", side_effect=failed), \
             patch.object(smorfia.subprocess, "Popen") as spawn:
            smorfia.Smorfia.finalize_and_paste(picker, {"char": self.emoji})
        spawn.assert_not_called()
        picker.close_app.assert_called_once()

    def test_can_revoke_opt_in_when_dependencies_are_down(self):
        picker = self.picker(enabled=False)
        picker.config = {"plasma_wayland_auto_paste": True}
        picker.auto_paste_available = False
        event = SimpleNamespace(
            keyval=smorfia.Gdk.KEY_p,
            state=smorfia.Gdk.ModifierType.CONTROL_MASK | smorfia.Gdk.ModifierType.MOD1_MASK,
        )
        self.assertTrue(smorfia.Smorfia.on_key_press(picker, None, event))
        self.assertFalse(picker.config["plasma_wayland_auto_paste"])

    @staticmethod
    def picker(*, enabled=True, active=True):
        picker = Mock(buffer_emojis=[], auto_paste_enabled=enabled, target_window=None, wayland_session=True)
        picker.is_active.return_value = active
        picker.supports_skin_tone.return_value = False
        picker.strip_skin_tones.side_effect = lambda text: text
        picker.plasma_paste.copy.return_value = True
        return picker
