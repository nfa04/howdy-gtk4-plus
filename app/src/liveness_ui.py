"""Settings group for Howdy's "nod" liveness check (rubberstamps)."""
from typing import Optional

from gi.repository import Adw, GLib, Gtk

from i18n import _


class LivenessGroup(Adw.PreferencesGroup):
    def __init__(self, window) -> None:
        super().__init__(title=_("Liveness check"))
        self.window = window
        self._loading = False
        self._timer = 0
        self.switch_row = Adw.SwitchRow(
            title=_("Require a nod"), subtitle=_(
                "Basic protection against photos. Nod slightly after your face is recognised."))
        self.timeout_row = Adw.SpinRow.new_with_range(3, 15, 1)
        self.timeout_row.set_title(_("Time to nod in seconds"))
        self.timeout_row.set_subtitle(_("If you do not nod in time, recognition fails and the password is used."))
        note = Adw.ActionRow(title=_("Face recognition is a convenience, not strong security."), title_lines=0,
                             subtitle=_("A determined attacker can fool it. Keep a strong password."), subtitle_lines=0)
        note.add_prefix(Gtk.Image(icon_name="dialog-information-symbolic"))
        for row in (self.switch_row, self.timeout_row, note):
            self.add(row)
        self.switch_row.connect("notify::active", self._on_changed)
        self.timeout_row.connect("notify::value", self._on_changed)

    def on_status(self, status: dict) -> None:
        if "liveness_enabled" not in status:
            return
        self._loading = True
        self.switch_row.set_active(bool(status["liveness_enabled"]))
        self.timeout_row.set_value(float(status.get("liveness_timeout_s", 5)))
        self.timeout_row.set_sensitive(self.switch_row.get_active())
        self._loading = False

    def _on_changed(self, *_args) -> None:
        if self._loading:
            return
        self.timeout_row.set_sensitive(self.switch_row.get_active())
        if self._timer:
            GLib.source_remove(self._timer)
        self._timer = GLib.timeout_add(400, self._apply)  # debounce the spin button

    def _apply(self) -> bool:
        self._timer = 0
        enabled, timeout = self.switch_row.get_active(), int(self.timeout_row.get_value())

        def cb(_res, err: Optional[str]) -> None:
            if err:
                self.window.toast(err)
                self.on_status(self.window.status)
            else:
                self.window.toast(_("Liveness check enabled") if enabled else _("Liveness check disabled"))
        self.window.client.set_liveness(enabled, timeout, cb)
        return False
