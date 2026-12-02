"""Activity tab: recent face unlock attempts with optional photos (admin only)."""
from typing import Optional

from gi.repository import Adw, GLib, Gdk, Gtk

from i18n import _

LIMIT = 300
MAX_THUMBNAILS = 40  # each photo is one D-Bus call; the rest open on demand only
THUMB_W, THUMB_H = 64, 48

PLACES = {
    "login": _("Login screen"),
    "lock": _("Lock screen"),
    "sudo": _("sudo"),
    "polkit": _("Administrator prompt"),
    "other": _("Other"),
    "": _("Unknown"),
}
RESULTS = {
    "success": ("object-select-symbolic", _("Unlocked by face"), "success"),
    "failure": ("dialog-warning-symbolic", _("Face not recognised"), "warning"),
    "skipped-by-policy": ("changes-prevent-symbolic", _("Password required by policy"), "dim-label"),
    "error": ("dialog-error-symbolic", _("Error"), "error"),
}


def place_name(place: str) -> str:
    return PLACES.get(place, PLACES["other"])


def result_info(result: str) -> tuple:
    return RESULTS.get(result, RESULTS["error"])


def day_title(day: GLib.DateTime, today: GLib.DateTime) -> str:
    delta = today.difference(day) // GLib.TIME_SPAN_DAY
    if delta == 0:
        return _("Today")
    if delta == 1:
        return _("Yesterday")
    return day.format("%x")


def day_start(unix: int) -> GLib.DateTime:
    dt = GLib.DateTime.new_from_unix_local(unix)
    return GLib.DateTime.new_local(dt.get_year(), dt.get_month(), dt.get_day_of_month(), 0, 0, 0)


class ActivityTab(Adw.Bin):
    def __init__(self, window) -> None:
        super().__init__()
        self.window = window
        self._unlocked = False
        self._loading = False
        self._textures: dict = {}
        self._queue: list = []
        self._fetching = False
        self._generation = 0
        self._groups: list = []

        # Locked
        self.locked_page = Adw.StatusPage(
            icon_name="document-open-recent-symbolic", title=_("Activity is private"),
            description=_("Recent face unlock attempts, and photos if you turn them on, can only be seen by "
                          "administrators. You will be asked to authenticate."))
        self.show_button = Gtk.Button(label=_("Show activity"), halign=Gtk.Align.CENTER)
        self.show_button.add_css_class("pill")
        self.show_button.add_css_class("suggested-action")
        self.show_button.connect("clicked", lambda _b: self.reload(user_initiated=True))
        self.locked_page.set_child(self.show_button)

        # Unlocked
        self.page = Adw.PreferencesPage()
        self.record_failed = Adw.SwitchRow(title=_("Save photos of failed attempts"), subtitle_lines=0)
        self.record_ok = Adw.SwitchRow(title=_("Save photos of successful attempts"), subtitle_lines=0)
        self.record_failed.set_subtitle(_("Shows who tried to unlock your computer."))
        self.record_ok.set_subtitle(_("Photos are stored in /var/log/howdy/snapshots and only administrators can view them."))
        self.record_failed.connect("notify::active", self._on_record_toggled, "save_failed")
        self.record_ok.connect("notify::active", self._on_record_toggled, "save_successful")
        recording = Adw.PreferencesGroup(title=_("Recording"))
        recording.add(self.record_failed)
        recording.add(self.record_ok)
        self.page.add(recording)

        self.spinner = Adw.Spinner(visible=False)
        refresh = Gtk.Button(icon_name="view-refresh-symbolic", valign=Gtk.Align.CENTER, tooltip_text=_("Refresh"))
        refresh.add_css_class("flat")
        refresh.connect("clicked", lambda _b: self.reload(user_initiated=True))
        self.clear_button = Gtk.Button(icon_name="user-trash-symbolic", valign=Gtk.Align.CENTER,
                                       tooltip_text=_("Clear activity"))
        self.clear_button.add_css_class("flat")
        self.clear_button.connect("clicked", self._on_clear)
        suffix = Gtk.Box(spacing=6)
        for w in (self.spinner, refresh, self.clear_button):
            suffix.append(w)
        self.recent = Adw.PreferencesGroup(title=_("Recent attempts"))
        self.recent.set_header_suffix(suffix)
        self.empty = Adw.StatusPage(icon_name="document-open-recent-symbolic",
                                    title=_("No face unlock attempts yet"), visible=False)
        self.empty.add_css_class("compact")
        self.recent.add(self.empty)
        self.page.add(self.recent)

        self.stack = Gtk.Stack()
        self.stack.add_named(self.locked_page, "locked")
        self.stack.add_named(self.page, "list")
        self.set_child(self.stack)

    # --- state ---------------------------------------------------------------------------------

    def on_status(self, status: dict) -> None:
        self._loading = True
        self.record_failed.set_active(bool(status.get("snapshots_failed", False)))
        self.record_ok.set_active(bool(status.get("snapshots_successful", False)))
        self._loading = False

    def on_changed(self) -> None:
        if self._unlocked:
            self.reload()

    def reload(self, user_initiated: bool = False) -> None:
        self.spinner.set_visible(self._unlocked)
        self.show_button.set_sensitive(False)

        def cb(attempts, err):
            self.spinner.set_visible(False)
            self.show_button.set_sensitive(True)
            if err is not None:
                self.window.toast(err)
                return
            self._unlocked = True
            self.stack.set_visible_child_name("list")
            self._populate(attempts or [])
        self.window.client.list_attempts(LIMIT, cb)

    def _populate(self, attempts: list) -> None:
        for group in self._groups:
            self.page.remove(group)
        self._groups = []
        self._generation += 1
        self._queue = []
        self.empty.set_visible(not attempts)
        self.clear_button.set_sensitive(bool(attempts))
        today = day_start(GLib.DateTime.new_now_local().to_unix())
        group: Optional[Adw.PreferencesGroup] = None
        current = None
        thumbs = 0
        for when, user, place, result, snapshot_id in attempts:
            day = day_start(when)
            if current is None or day.to_unix() != current:
                current = day.to_unix()
                group = Adw.PreferencesGroup(title=day_title(day, today))
                self.page.add(group)
                self._groups.append(group)
            row = self._make_row(when, user, place, result, snapshot_id, thumbs < MAX_THUMBNAILS)
            if snapshot_id:
                thumbs += 1
            group.add(row)
        self.start_thumbnails()

    def _make_row(self, when: int, user: str, place: str, result: str, snapshot_id: str, thumbnail: bool):
        icon, title, css = result_info(result)
        row = Adw.ActionRow(title=title, title_lines=0, subtitle_lines=0)
        time_text = GLib.DateTime.new_from_unix_local(when).format("%H:%M")
        row.set_subtitle(" · ".join(p for p in (place_name(place), user, time_text) if p))
        image = Gtk.Image(icon_name=icon)
        image.add_css_class(css)
        row.add_prefix(image)
        if snapshot_id:
            picture = Gtk.Picture(content_fit=Gtk.ContentFit.COVER, width_request=THUMB_W, height_request=THUMB_H,
                                  valign=Gtk.Align.CENTER, can_shrink=True)
            picture.set_size_request(THUMB_W, THUMB_H)
            picture.add_css_class("card")
            picture.set_overflow(Gtk.Overflow.HIDDEN)
            row.add_suffix(picture)
            row.set_activatable(True)
            row.connect("activated", lambda _r, sid=snapshot_id, t=title: self._open_viewer(sid, t))
            cached = self._textures.get(snapshot_id)
            if cached:
                picture.set_paintable(cached)
            elif thumbnail:
                self._queue.append((self._generation, snapshot_id, picture))
        return row

    # --- thumbnails ----------------------------------------------------------------------------

    def start_thumbnails(self) -> None:
        self._next_thumbnail()

    def _next_thumbnail(self) -> None:
        if self._fetching:
            return
        while self._queue:
            generation, snapshot_id, picture = self._queue.pop(0)
            if generation != self._generation:
                continue
            self._fetching = True

            def done(texture, _err, picture=picture):
                self._fetching = False
                if texture is not None:
                    picture.set_paintable(texture)
                self._next_thumbnail()
            self._fetch_texture(snapshot_id, done)
            return

    def _fetch_texture(self, snapshot_id: str, done) -> None:
        if snapshot_id in self._textures:
            done(self._textures[snapshot_id], None)
            return

        def cb(data, err):
            texture = None
            if err is None and data is not None:
                try:
                    texture = Gdk.Texture.new_from_bytes(data)
                    self._textures[snapshot_id] = texture
                except GLib.Error as e:
                    err = e.message
            done(texture, err)
        self.window.client.get_snapshot(snapshot_id, cb)

    def _open_viewer(self, snapshot_id: str, title: str) -> None:
        picture = Gtk.Picture(content_fit=Gtk.ContentFit.CONTAIN, can_shrink=True)
        spinner = Adw.Spinner(halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER, width_request=32, height_request=32)
        stack = Gtk.Stack()
        stack.add_named(spinner, "loading")
        stack.add_named(picture, "image")
        view = Adw.ToolbarView(content=stack)
        view.add_top_bar(Adw.HeaderBar())
        dialog = Adw.Dialog(title=title, child=view, content_width=720, content_height=480)

        def done(texture, err):
            if texture is None:
                dialog.close()
                self.window.toast(err or _("The photo could not be loaded."))
                return
            picture.set_paintable(texture)
            stack.set_visible_child_name("image")
        self._fetch_texture(snapshot_id, done)
        dialog.present(self.window)

    # --- actions -------------------------------------------------------------------------------

    def _on_record_toggled(self, row: Adw.SwitchRow, _pspec, key: str) -> None:
        if self._loading:
            return
        wanted = row.get_active()

        def cb(_res, err):
            if err is not None:
                self.window.toast(err)
                self._loading = True
                row.set_active(not wanted)
                self._loading = False
        self.window.client.set_config({key: "true" if wanted else "false"}, cb)

    def _on_clear(self, _button) -> None:
        dialog = Adw.AlertDialog(
            heading=_("Clear activity?"),
            body=_("This deletes all saved photos and the history of unlock attempts that Howdy keeps. "
                   "It cannot be undone."))
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("clear", _("Clear"))
        dialog.set_response_appearance("clear", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")

        def chosen(_d, response):
            if response != "clear":
                return

            def cb(_res, err):
                if err is not None:
                    self.window.toast(err)
                    return
                self._textures.clear()
                self.window.toast(_("Activity cleared"))
                self.reload()
            self.window.client.clear_activity(cb)
        dialog.connect("response", chosen)
        dialog.present(self.window)
