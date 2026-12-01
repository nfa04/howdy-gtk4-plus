"""Models tab: list, add and remove face models."""
from typing import Optional

from gi.repository import Adw, GLib, Gtk

from i18n import _

MAX_LABEL = 24


def clean_label(text: str) -> str:
    return text.replace(",", "").strip()[:MAX_LABEL]


class AddFaceDialog(Adw.Dialog):
    """Asks for a label, then scans while AddModel runs."""

    def __init__(self, window, user: str) -> None:
        super().__init__(title=_("Add face"), content_width=420)
        self.window = window
        self.user = user

        self.entry = Adw.EntryRow(title=_("Label"), text=_("Face model"))
        self.entry.connect("changed", self._on_changed)
        self.entry.connect("entry-activated", self._start)
        group = Adw.PreferencesGroup(description=_("Choose a name to tell your face models apart."))
        group.add(self.entry)
        self.start_button = Gtk.Button(label=_("Start scan"), halign=Gtk.Align.CENTER,
                                       css_classes=["suggested-action", "pill"])
        self.start_button.connect("clicked", self._start)
        form = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24, margin_top=12, margin_bottom=24,
                       margin_start=12, margin_end=12)
        form.append(group)
        form.append(self.start_button)

        scanning = Adw.StatusPage(title=_("Look directly at the camera"),
                                  description=_("Keep still for a few seconds."),
                                  child=Adw.Spinner(width_request=48, height_request=48, halign=Gtk.Align.CENTER))

        self.stack = Gtk.Stack(vhomogeneous=False)
        self.stack.add_named(form, "form")
        self.stack.add_named(scanning, "scanning")

        view = Adw.ToolbarView(content=self.stack)
        view.add_top_bar(Adw.HeaderBar())
        self.set_child(view)
        self.set_focus(self.entry)

    def _on_changed(self, entry) -> None:
        text = entry.get_text()
        cleaned = text.replace(",", "")[:MAX_LABEL]
        if cleaned != text:
            entry.set_text(cleaned)
            entry.set_position(-1)
        self.start_button.set_sensitive(bool(cleaned.strip()))

    def _start(self, *_args) -> None:
        label = clean_label(self.entry.get_text())
        if not label or self.stack.get_visible_child_name() == "scanning":
            return
        self.window.video_tab.stop()
        self.stack.set_visible_child_name("scanning")
        self.set_can_close(False)
        self.window.client.add_model(self.user, label, self._done)

    def _done(self, _result, err: Optional[str]) -> None:
        self.set_can_close(True)
        if err:
            self.stack.set_visible_child_name("form")
            self.window.toast(err)
            return
        self.window.toast(_("Face added"))
        self.close()


class ModelsTab(Adw.PreferencesPage):
    def __init__(self, window) -> None:
        super().__init__()
        self.window = window
        self.users: list = []
        self.user = ""
        self._loading = False
        self._generation = 0

        self.user_row = Adw.ComboRow(title=_("Show faces for"), model=Gtk.StringList())
        self.user_row.connect("notify::selected", self._on_user_selected)
        add_user = Gtk.Button(icon_name="list-add-symbolic", valign=Gtk.Align.CENTER, css_classes=["flat"],
                              tooltip_text=_("Add user…"))
        add_user.update_property([Gtk.AccessibleProperty.LABEL], [_("Add user")])
        add_user.connect("clicked", self._on_add_user)
        self.user_row.add_suffix(add_user)
        user_group = Adw.PreferencesGroup()
        user_group.add(self.user_row)
        self.add(user_group)

        self.listbox = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list"])
        empty = Adw.StatusPage(icon_name="avatar-default-symbolic", title=_("No faces yet"),
                               description=_("Add your face so you can use it to log in and unlock."),
                               css_classes=["compact"])
        self.empty_button = Gtk.Button(label=_("Add face…"), halign=Gtk.Align.CENTER,
                                       css_classes=["suggested-action", "pill"])
        self.empty_button.connect("clicked", self._on_add_face)
        empty.set_child(self.empty_button)
        self.content = Gtk.Stack()
        self.content.add_named(self.listbox, "list")
        self.content.add_named(empty, "empty")
        self.content.set_visible_child_name("empty")

        self.add_button = Gtk.Button(label=_("Add face…"), valign=Gtk.Align.CENTER, css_classes=["suggested-action"])
        self.add_button.connect("clicked", self._on_add_face)
        self.test_button = Gtk.Button(label=_("Test"), valign=Gtk.Align.CENTER, tooltip_text=_("Test face recognition"))
        self.test_button.connect("clicked", lambda _b: self.window.open_test_recognition(self.user_arg))
        suffix = Gtk.Box(spacing=6)
        suffix.append(self.test_button)
        suffix.append(self.add_button)
        self.models_group = Adw.PreferencesGroup(title=_("Face models"), header_suffix=suffix)
        self.models_group.add(self.content)
        self.add(self.models_group)

    @property
    def user_arg(self) -> str:
        return "" if self.user in ("", self.window.caller) else self.user

    def reload(self) -> None:
        self.window.client.list_users(self._on_users)

    def _on_users(self, users, err: Optional[str]) -> None:
        if err:
            self.window.toast(err)
            users = []
        names = set(users) | set(self.users if self.user else [])
        if self.window.caller:
            names.add(self.window.caller)
        ordered = sorted(names, key=lambda n: (n != self.window.caller, n))
        current = self.user or self.window.caller
        self._loading = True
        self.users = ordered
        self.user_row.set_model(Gtk.StringList.new(ordered))
        if current in ordered:
            self.user_row.set_selected(ordered.index(current))
        self.user = ordered[self.user_row.get_selected()] if ordered else ""
        self._loading = False
        self.load_models()

    def _on_user_selected(self, *_args) -> None:
        if self._loading or not self.users:
            return
        self.user = self.users[self.user_row.get_selected()]
        self.load_models()

    def load_models(self) -> None:
        self._generation += 1
        gen = self._generation
        user = self.user_arg
        own = user == ""

        def cb(models, err):
            if gen != self._generation:
                return
            if err:
                self.window.toast(err)
                models = []
            self._fill(models or [])
            if own and not err:
                self.window.on_own_models(len(models))
        self.window.client.list_models(user, cb)

    def _fill(self, models: list) -> None:
        self.listbox.remove_all()
        for model_id, created, label in models:
            row = Adw.ActionRow(title=GLib.markup_escape_text(label), subtitle=_("Created {date} · ID {id}").format(
                date=GLib.markup_escape_text(created), id=model_id))
            delete = Gtk.Button(icon_name="user-trash-symbolic", valign=Gtk.Align.CENTER,
                                css_classes=["flat"], tooltip_text=_("Delete face model"))
            delete.update_property([Gtk.AccessibleProperty.LABEL], [_("Delete {}").format(label)])
            delete.connect("clicked", self._on_delete, model_id, label)
            row.add_suffix(delete)
            self.listbox.append(row)
        self.content.set_visible_child_name("list" if models else "empty")
        self.add_button.set_visible(bool(models))
        self.test_button.set_visible(bool(models))

    def _on_delete(self, _button, model_id: int, label: str) -> None:
        dialog = Adw.AlertDialog(heading=_("Delete face model?"),
                                 body=_("“{name}” (ID {id}) will no longer unlock this account.").format(name=label, id=model_id))
        dialog.add_responses("cancel", _("Cancel"), "delete", _("Delete"))
        dialog.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")

        def response(_d, resp):
            if resp != "delete":
                return

            def done(_res, err):
                if err:
                    self.window.toast(err)
                else:
                    self.window.toast(_("Face model deleted"))
            self.window.client.remove_model(self.user_arg, model_id, done)
        dialog.connect("response", response)
        dialog.present(self.window)

    def add_face(self) -> None:
        self._on_add_face()

    def _on_add_face(self, *_args) -> None:
        if not self.user:
            return
        AddFaceDialog(self.window, self.user_arg).present(self.window)

    def _on_add_user(self, *_args) -> None:
        entry = Gtk.Entry(placeholder_text=_("Username"), activates_default=True)
        dialog = Adw.AlertDialog(heading=_("Add user"), body=_("Enter the username of the account to manage. You may be asked to authenticate."))
        dialog.set_extra_child(entry)
        dialog.add_responses("cancel", _("Cancel"), "add", _("Add"))
        dialog.set_response_appearance("add", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("add")
        dialog.set_close_response("cancel")

        def response(_d, resp):
            name = entry.get_text().strip()
            if resp != "add" or not name:
                return
            if name not in self.users:
                self.users = sorted(set(self.users) | {name}, key=lambda n: (n != self.window.caller, n))
            self.user = name
            self._loading = True
            self.user_row.set_model(Gtk.StringList.new(self.users))
            self.user_row.set_selected(self.users.index(name))
            self._loading = False
            self.load_models()
        dialog.connect("response", response)
        dialog.present(self.window)
