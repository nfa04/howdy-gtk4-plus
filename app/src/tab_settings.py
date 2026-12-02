"""Settings tab: system integration, camera and recognition options."""
from typing import Optional

from gi.repository import Adw, GLib, Gtk

from camera_check_ui import CameraCheckRows
from i18n import _
from liveness_ui import LivenessGroup

BOOL_KEYS = ("abort_if_ssh", "abort_if_lid_closed", "detection_notice")
BLOCK_REASONS = {
    "with-pam-u2f-2fa": _("Not available while a security key (pam-u2f) is required as a second factor, because a face match would bypass it."),
}


WINDOW_CHOICES = ((15, _("15 minutes")), (30, _("30 minutes")), (60, _("1 hour")), (240, _("4 hours")),
                  (480, _("8 hours")), (0, _("Always")))
PLACE_ROWS = (
    ("allow_login_screen", _("Login screen")),
    ("allow_lock_screen", _("Lock screen")),
    ("allow_sudo", _("sudo in the terminal")),
    ("allow_polkit", _("Administrator prompts")),
    ("allow_other", _("Other (su, run0)")),
)
STATE_REFRESH_SECONDS = 60


def describe_policy_state(state: dict) -> str:
    """One-line explanation of what face unlock would do at the lock screen right now."""
    import time
    reason = state.get("reason", "")
    if reason == "gate-missing":
        return _("Gate not installed — reinstall howdy-service")
    if state.get("face_allowed"):
        ends = int(state.get("window_ends", 0))
        if reason == "ok" and ends > 0:
            return _("Face unlock available until {}").format(time.strftime("%H:%M", time.localtime(ends)))
        if reason == "not-locked":
            return _("Face unlock will be available after you lock the screen")
        return _("Face unlock available")
    return {
        "after-boot": _("Password needed: first login after restart"),
        "window-expired": _("Password needed: the screen has been locked for too long"),
        "place-disabled": _("Face unlock is turned off for the lock screen"),
    }.get(reason, _("Password needed"))


def parse_bool(value: str, default: bool = False) -> bool:
    if value is None or value == "":
        return default
    return value.strip().lower() in ("true", "yes", "1", "on")


def fmt_bool(value: bool) -> str:
    return "true" if value else "false"


class SettingsTab(Adw.PreferencesPage):
    def __init__(self, window) -> None:
        super().__init__()
        self.window = window
        self._loading = False
        self._loaded: dict = {}
        self._cameras: list = []  # (path, name, is_ir)
        self._device_path = ""

        # System integration
        self.pam_row = Adw.SwitchRow(title=_("Use face recognition to log in and unlock"))
        self.pam_row.connect("notify::active", self._on_pam_toggled)
        self.pam_help = Adw.ExpanderRow(title=_("Set up manually"), visible=False)
        help_row = Adw.ActionRow(title=_("Add these two lines to your PAM configuration"), subtitle="auth [success=ignore default=1] pam_exec.so quiet /usr/libexec/howdy-gate\nauth [success=end default=ignore] pam_howdy.so",
                                 subtitle_selectable=True)
        help_row.add_css_class("monospace")
        self.pam_help.add_row(help_row)
        self.pam_help.add_row(Adw.ActionRow(
            title=_("Place them, in this order, near the top of the auth section of the files used for login and unlocking, for example /etc/pam.d/system-auth."),
            title_lines=0))
        keyring = Adw.ActionRow(title=_("Face login does not unlock the GNOME keyring"),
                                subtitle=_("Saved passwords stay locked until you enter your password."),
                                title_lines=0, subtitle_lines=0)
        keyring.add_prefix(Gtk.Image(icon_name="dialog-information-symbolic"))
        face_button = Gtk.Button(label=_("Test"), valign=Gtk.Align.CENTER)
        face_button.connect("clicked", lambda _b: self.window.open_test_recognition(""))
        face_row = Adw.ActionRow(title=_("Test face recognition"),
                                 subtitle=_("Shows whether Howdy recognises you with the camera, without logging in."),
                                 subtitle_lines=0)
        face_row.add_suffix(face_button)
        face_row.set_activatable_widget(face_button)
        self.test_spinner = Adw.Spinner(visible=False, valign=Gtk.Align.CENTER)
        self.test_button = Gtk.Button(label=_("Test"), valign=Gtk.Align.CENTER, sensitive=False)
        self.test_button.connect("clicked", self._on_test)
        self.login_row = Adw.ActionRow(title=_("Test login prompt"), subtitle_lines=0, subtitle=_(
            "Runs a real authentication like sudo would (password fallback included)."))
        self.login_row.add_suffix(self.test_spinner)
        self.login_row.add_suffix(self.test_button)
        self.login_row.set_activatable_widget(self.test_button)
        system = Adw.PreferencesGroup(title=_("System integration"))
        for row in (self.pam_row, self.pam_help, face_row, self.login_row, keyring):
            system.add(row)
        self.add(system)

        # Security (unlock policy); every change is applied immediately
        self._policy_loading = False
        self._state_timer = 0
        self.state_row = Adw.ActionRow(title=_("Status"), subtitle=_("Loading…"), subtitle_lines=0)
        self.state_row.add_prefix(Gtk.Image(icon_name="security-medium-symbolic"))
        self.boot_row = Adw.SwitchRow(title=_("Require password after restart"), subtitle=_("Also unlocks your keyring"))
        self.boot_row.connect("notify::active", self._on_policy_edited, "require_password_after_boot")
        self.window_row = Adw.ComboRow(
            title=_("Face unlock after locking"),
            subtitle=_("Only applies to the lock screen. sudo and administrator prompts are not time limited."),
            model=Gtk.StringList.new([label for _m, label in WINDOW_CHOICES]))
        self.window_row.connect("notify::selected", self._on_window_edited)
        self.places_row = Adw.ExpanderRow(title=_("Where to use face recognition"))
        self.place_rows = {}
        for key, label in PLACE_ROWS:
            row = Adw.SwitchRow(title=label)
            row.connect("notify::active", self._on_policy_edited, key)
            self.place_rows[key] = row
            self.places_row.add_row(row)
        security = Adw.PreferencesGroup(title=_("Security"), description=_(
            "When face recognition is not allowed, your password or fingerprint is asked instead."))
        for row in (self.state_row, self.boot_row, self.window_row, self.places_row):
            security.add(row)
        self.add(security)
        self.connect("map", self._on_map)
        self.connect("unmap", self._on_unmap)

        # Camera
        self.camera_row = Adw.ComboRow(title=_("Camera"), model=Gtk.StringList())
        self.camera_row.connect("notify::selected", self._on_edited)
        self.detect_button = Gtk.Button(label=_("Detect"), valign=Gtk.Align.CENTER)
        self.detect_button.connect("clicked", self._on_detect)
        self.detect_spinner = Adw.Spinner(visible=False)
        detect_row = Adw.ActionRow(title=_("Detect IR cameras"), subtitle_lines=0, subtitle=_(
            "Opens each camera briefly to tell infrared ones apart."))
        detect_row.add_suffix(self.detect_spinner)
        detect_row.add_suffix(self.detect_button)
        detect_row.set_activatable_widget(self.detect_button)
        camera = Adw.PreferencesGroup(title=_("Camera"))
        camera.add(self.camera_row)
        camera.add(detect_row)
        self.camera_check = CameraCheckRows(window, self._selected_path)
        for row in self.camera_check.rows:
            camera.add(row)
        self.add(camera)

        # Recognition
        self.enabled_row = Adw.SwitchRow(title=_("Use face authentication"))
        self.certainty_row = Adw.SpinRow.new_with_range(1, 10, 0.1)
        self.certainty_row.set_title(_("Certainty"))
        self.certainty_row.set_subtitle(_("How close a face has to match a saved model. Lower is stricter, values above 5 are not recommended."))
        self.certainty_row.set_digits(1)
        self.timeout_row = Adw.SpinRow.new_with_range(1, 60, 1)
        self.timeout_row.set_title(_("Timeout in seconds"))
        self.timeout_row.set_subtitle(_("How long to look for a known face before falling back to the password."))
        self.dark_row = Adw.SpinRow.new_with_range(0, 100, 1)
        self.dark_row.set_title(_("Dark frame threshold in %"))
        self.dark_row.set_subtitle(_("Frames darker than this are skipped. Lower this if all frames are reported as too dark."))
        self.ssh_row = Adw.SwitchRow(title=_("Disable in remote (SSH) sessions"))
        self.lid_row = Adw.SwitchRow(title=_("Disable when the laptop lid is closed"))
        self.notice_row = Adw.SwitchRow(title=_("Show notice while scanning"),
                                        subtitle=_("Shows a message in the terminal while Howdy looks for your face."))
        recognition = Adw.PreferencesGroup(title=_("Recognition"))
        for row in (self.enabled_row, self.certainty_row, self.timeout_row, self.dark_row, self.ssh_row, self.lid_row, self.notice_row):
            recognition.add(row)
        for row in (self.enabled_row, self.ssh_row, self.lid_row, self.notice_row):
            row.connect("notify::active", self._on_edited)
        for row in (self.certainty_row, self.timeout_row, self.dark_row):
            row.connect("notify::value", self._on_edited)
        self.add(recognition)

        self.apply_button = Gtk.Button(label=_("Apply"), halign=Gtk.Align.CENTER, sensitive=False,
                                       css_classes=["suggested-action", "pill"])
        self.apply_button.connect("clicked", self._on_apply)
        apply_group = Adw.PreferencesGroup()
        apply_group.add(self.apply_button)
        self.add(apply_group)

        # Liveness check
        self.liveness_group = LivenessGroup(window)
        self.add(self.liveness_group)

    # Loading

    def on_status(self, status: dict) -> None:
        self._loading = True
        enabled = bool(status.get("pam_enabled", False))
        backend = status.get("pam_backend", "")
        blocked = status.get("pam_blocked_reason", "")
        manageable = bool(status.get("pam_manageable", False))
        self.liveness_group.on_status(status)
        self.pam_row.set_active(enabled)
        self.test_button.set_sensitive(enabled)
        self.pam_row.set_subtitle(_("Backend: {}").format(backend) if backend else "")
        self.pam_row.set_sensitive(manageable and not blocked)
        self.pam_help.set_visible(not manageable or backend == "manual")
        if blocked:
            self.pam_row.set_subtitle(BLOCK_REASONS.get(blocked, _("Blocked by: {}").format(blocked)))
        elif not manageable:
            self.pam_row.set_subtitle(_("Automatic setup is not supported on this system ({}). Use the instructions below.").format(backend or _("unknown backend")))
        self._loading = False

    # Security (unlock policy)

    def _on_map(self, *_a) -> None:
        self.reload_policy()
        if not self._state_timer:
            self._state_timer = GLib.timeout_add_seconds(STATE_REFRESH_SECONDS, self._tick_state)

    def _on_unmap(self, *_a) -> None:
        if self._state_timer:
            GLib.source_remove(self._state_timer)
            self._state_timer = 0

    def _tick_state(self) -> bool:
        self.reload_policy_state()
        return True

    def reload_policy(self) -> None:
        self.window.client.get_policy(self._on_policy)
        self.reload_policy_state()

    def reload_policy_state(self) -> None:
        def cb(state, err):
            if err:
                self.state_row.set_subtitle(err)
            else:
                self.state_row.set_subtitle(describe_policy_state(state))
        self.window.client.get_policy_state(cb)

    def _on_policy(self, policy: Optional[dict], err: Optional[str]) -> None:
        if err or not policy:
            return
        self._policy_loading = True
        self.boot_row.set_active(bool(policy.get("require_password_after_boot", True)))
        minutes = int(policy.get("face_window_minutes", 60))
        choices = [m for m, _l in WINDOW_CHOICES]
        if minutes not in choices:  # set by hand in policy.ini: show it as an extra entry
            choices.append(minutes)
            labels = [label for _m, label in WINDOW_CHOICES] + [_("{} minutes").format(minutes)]
            self.window_row.set_model(Gtk.StringList.new(labels))
        elif self.window_row.get_model().get_n_items() != len(WINDOW_CHOICES):
            self.window_row.set_model(Gtk.StringList.new([label for _m, label in WINDOW_CHOICES]))
        self._window_choices = choices
        self.window_row.set_selected(choices.index(minutes))
        for key, row in self.place_rows.items():
            row.set_active(bool(policy.get(key, False)))
        self._policy_loading = False

    def _send_policy(self, changes: dict) -> None:
        def cb(_res, err):
            if err:
                self.window.toast(err)
                self.reload_policy()  # put the switches back to what is really stored
            else:
                self.reload_policy_state()
        self.window.client.set_policy(changes, cb)

    def _on_policy_edited(self, row, _pspec, key: str) -> None:
        if not self._policy_loading:
            self._send_policy({key: row.get_active()})

    def _on_window_edited(self, *_args) -> None:
        if self._policy_loading:
            return
        choices = getattr(self, "_window_choices", [m for m, _l in WINDOW_CHOICES])
        i = self.window_row.get_selected()
        if 0 <= i < len(choices):
            self._send_policy({"face_window_minutes": choices[i]})

    def reload(self, only_if_clean: bool = False) -> None:
        if only_if_clean and self.apply_button.get_sensitive():
            return
        self.window.client.get_config(self._on_config)

    def _on_config(self, config: Optional[dict], err: Optional[str]) -> None:
        if err:
            self.window.toast(err)
            return
        self._loading = True
        self.enabled_row.set_active(not parse_bool(config.get("disabled"), False))
        self.certainty_row.set_value(float(config.get("certainty") or 3.5))
        self.timeout_row.set_value(float(config.get("timeout") or 4))
        self.dark_row.set_value(float(config.get("dark_threshold") or 60))
        self.ssh_row.set_active(parse_bool(config.get("abort_if_ssh"), True))
        self.lid_row.set_active(parse_bool(config.get("abort_if_lid_closed"), True))
        self.notice_row.set_active(parse_bool(config.get("detection_notice"), False))
        self._device_path = config.get("device_path", "")
        self._loading = False
        self._loaded = self._current()
        self._loaded["device_path"] = self._device_path
        self.window.client.list_cameras(False, self._on_cameras)

    def _on_cameras(self, cameras, err: Optional[str]) -> None:
        if err:
            self.window.toast(err)
            cameras = []
        self._set_cameras(list(cameras or []), self._device_path)

    def _set_cameras(self, cameras: list, selected_path: str) -> None:
        if selected_path and selected_path not in [c[0] for c in cameras]:
            cameras.append((selected_path, selected_path, False))
        self._cameras = cameras
        labels = [f"{name} ({_('IR')})" if ir else name for _path, name, ir in cameras]
        self._loading = True
        self.camera_row.set_model(Gtk.StringList.new(labels))
        for i, cam in enumerate(cameras):
            if cam[0] == selected_path:
                self.camera_row.set_selected(i)
        self._device_path = selected_path
        self._loading = False
        self._update_camera_subtitle()
        self._update_dirty()

    def _selected_path(self) -> str:
        i = self.camera_row.get_selected()
        return self._cameras[i][0] if 0 <= i < len(self._cameras) else self._device_path

    def _update_camera_subtitle(self) -> None:
        self.camera_row.set_subtitle(GLib.markup_escape_text(self._selected_path()))

    def _on_detect(self, _button) -> None:
        self.detect_button.set_sensitive(False)
        self.detect_spinner.set_visible(True)
        keep = self._selected_path()

        def cb(cameras, err):
            self.detect_button.set_sensitive(True)
            self.detect_spinner.set_visible(False)
            if err:
                self.window.toast(err)
                return
            self._set_cameras(list(cameras), keep)
            count = sum(1 for c in cameras if c[2])
            self.window.toast(_("Found {} infrared camera(s)").format(count) if count else _("No infrared camera found"))
        self.window.client.list_cameras(True, cb)

    # Editing

    def _current(self) -> dict:
        return {
            "disabled": fmt_bool(not self.enabled_row.get_active()),
            "certainty": f"{self.certainty_row.get_value():.1f}",
            "timeout": str(int(self.timeout_row.get_value())),
            "dark_threshold": str(int(self.dark_row.get_value())),
            "abort_if_ssh": fmt_bool(self.ssh_row.get_active()),
            "abort_if_lid_closed": fmt_bool(self.lid_row.get_active()),
            "detection_notice": fmt_bool(self.notice_row.get_active()),
            "device_path": self._selected_path(),
        }

    def _changes(self) -> dict:
        current = self._current()
        return {k: v for k, v in current.items() if self._loaded.get(k) != v}

    def _update_dirty(self) -> None:
        self.apply_button.set_sensitive(bool(self._changes()))

    def _on_edited(self, *_args) -> None:
        if self._loading:
            return
        self.camera_check.reset()
        self._update_camera_subtitle()
        self._update_dirty()

    def _on_apply(self, _button) -> None:
        changes = self._changes()
        if not changes:
            return
        self.apply_button.set_sensitive(False)

        def cb(_res, err):
            if err:
                self.window.toast(err)
                self._update_dirty()
                return
            self.window.toast(_("Settings saved"))
            self._loaded = self._current()
            self._update_dirty()
        self.window.client.set_config(changes, cb)

    # System integration

    def _on_pam_toggled(self, *_args) -> None:
        if self._loading:
            return
        wanted = self.pam_row.get_active()
        self.pam_row.set_sensitive(False)

        def cb(_res, err):
            if err:
                self.window.toast(err)
                self._loading = True
                self.pam_row.set_active(not wanted)
                self._loading = False
            else:
                self.window.toast(_("Face login enabled") if wanted else _("Face login disabled"))
            self.pam_row.set_sensitive(True)
        self.window.client.set_pam_enabled(wanted, cb)

    def _on_test(self, _button) -> None:
        self.test_button.set_sensitive(False)
        self.test_spinner.set_visible(True)

        def cb(ok, err):
            self.test_spinner.set_visible(False)
            self.test_button.set_sensitive(bool(self.window.status.get("pam_enabled", False)))
            if err:
                self.window.toast(err)
            elif ok:
                self.window.toast(_("Authentication succeeded"))
            else:
                self.window.toast(_("Authentication failed"))
        self.window.client.verify(cb)
