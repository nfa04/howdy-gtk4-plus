"""Models tab: list, add and remove face models."""
from typing import Optional

from gi.repository import Adw, GLib, Gtk

from enroll import EnrollFlow
from i18n import _


class AddFaceDialog(Adw.Dialog):
    """Guided enrollment (see enroll.py): label, scan, automatic test, optionally more captures."""

    def __init__(self, window, user: str, taken: list) -> None:
        super().__init__(title=_("Add face"), content_width=440, content_height=560)
        self.window = window
        self.nav = Adw.NavigationView()
        self.set_child(self.nav)
        self.flow = EnrollFlow(window, self, self.nav, user, taken, self._finished)
        self.flow.start()

    def _finished(self, added: int) -> None:
        if added:
            self.window.toast(_("Face added") if added == 1 else _("{} faces added").format(added))
        self.close()


class ModelsTab(Adw.PreferencesPage):
    def __init__(self, window) -> None:
        super().__init__()
        self.window = window
        self.users: list = []
        self.user = ""
        self._loading = False
        self._generation = 0
        self._labels: list = []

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
        self._labels = [m[2] for m in models]
        for model_id, created, label in models:
            row = Adw.ActionRow(title=GLib.markup_escape_text(label), subtitle=_("Created {date} · ID {id}").format(
                date=GLib.markup_escape_text(created), id=model_id))
            rename = Gtk.Button(icon_name="document-edit-symbolic", valign=Gtk.Align.CENTER,
                                css_classes=["flat"], tooltip_text=_("Rename face model"))
            rename.update_property([Gtk.AccessibleProperty.LABEL], [_("Rename {}").format(label)])
            rename.connect("clicked", self._on_rename, model_id, label)
            row.add_suffix(rename)
            delete = Gtk.Button(icon_name="user-trash-symbolic", valign=Gtk.Align.CENTER,
                                css_classes=["flat"], tooltip_text=_("Delete face model"))
            delete.update_property([Gtk.AccessibleProperty.LABEL], [_("Delete {}").format(label)])
            delete.connect("clicked", self._on_delete, model_id, label)
            row.add_suffix(delete)
            self.listbox.append(row)
        self.content.set_visible_child_name("list" if models else "empty")
        self.add_button.set_visible(bool(models))
        self.test_button.set_visible(bool(models))

    def _on_rename(self, _button, model_id: int, label: str) -> None:
        entry = Gtk.Entry(text=label, max_length=24, activates_default=True)
        dialog = Adw.AlertDialog(heading=_("Rename face model"), body=_("Choose a new name (up to 24 characters)."))
        dialog.set_extra_child(entry)
        dialog.add_responses("cancel", _("Cancel"), "rename", _("Rename"))
        dialog.set_response_appearance("rename", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("rename")
        dialog.set_close_response("cancel")

        def changed(_e) -> None:
            dialog.set_response_enabled("rename", bool(entry.get_text().replace(",", "").strip()))
        entry.connect("changed", changed)

        def response(_d, resp):
            new = entry.get_text().replace(",", "").strip()[:24]
            if resp != "rename" or not new or new == label:
                return

            def done(_res, err):
                self.window.toast(err if err else _("Face model renamed"))
            self.window.client.rename_model(self.user_arg, model_id, new, done)
        dialog.connect("response", response)
        dialog.present(self.window)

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
        AddFaceDialog(self.window, self.user_arg, list(self._labels)).present(self.window)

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
