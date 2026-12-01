"""Dialog that runs Howdy's real matcher (TestRecognition) and shows the outcome."""
from typing import Optional

from gi.repository import Adw, GLib, Gtk, Pango

from i18n import _

IR_EMITTER_URL = "https://github.com/EmixamPP/linux-enable-ir-emitter"


class TestRecognitionDialog(Adw.Dialog):
    def __init__(self, window, user: str = "") -> None:
        super().__init__(title=_("Test face recognition"), content_width=420, content_height=480)
        self.window = window
        self.user = user
        self._gen = 0

        self.running = Adw.StatusPage(
            icon_name="camera-web-symbolic", title=_("Look at the camera"),
            description=_("Howdy is trying to recognise {}. This can take a few seconds.").format(
                GLib.markup_escape_text(user or window.caller or _("you"))),
            child=Adw.Spinner(width_request=48, height_request=48, halign=Gtk.Align.CENTER))

        self.result = Adw.StatusPage()
        self.details = Gtk.Label(wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, selectable=True, xalign=0, max_width_chars=40,
                                 hexpand=True, css_classes=["monospace", "caption"], visible=False)
        self.add_button = Gtk.Button(label=_("Add face…"), halign=Gtk.Align.CENTER,
                                     css_classes=["pill", "suggested-action"], visible=False)
        self.add_button.connect("clicked", self._on_add)
        self.again = Gtk.Button(label=_("Try again"), css_classes=["pill"])
        self.again.connect("clicked", lambda _b: self.start())
        close = Gtk.Button(label=_("Close"), css_classes=["pill"])
        close.connect("clicked", lambda _b: self.close())
        buttons = Gtk.Box(spacing=12, halign=Gtk.Align.CENTER)
        buttons.append(self.again)
        buttons.append(close)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        box.append(self.details)
        box.append(self.add_button)
        box.append(buttons)
        self.result.set_child(box)

        self.stack = Gtk.Stack(hhomogeneous=False, vhomogeneous=False, transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.stack.add_named(self.running, "running")
        self.stack.add_named(self.result, "result")
        view = Adw.ToolbarView(content=Gtk.ScrolledWindow(child=self.stack, hscrollbar_policy=Gtk.PolicyType.NEVER,
                                                          propagate_natural_height=True))
        view.add_top_bar(Adw.HeaderBar())
        self.set_child(view)
        self.connect("closed", lambda _d: self._on_closed())

    def _on_closed(self) -> None:
        self._gen += 1
        self.window.on_test_closed()

    def start(self) -> None:
        self._gen += 1
        gen = self._gen
        self.window.video_tab.stop()
        self.stack.set_visible_child_name("running")
        self.set_can_close(False)

        def cb(res, err: Optional[str]) -> None:
            if gen != self._gen:
                return
            self.set_can_close(True)
            if err:
                self._show("error", err)
            else:
                self._show(res[0], res[1])
        self.window.client.test_recognition(self.user, cb)

    def _on_add(self, _b) -> None:
        self.close()
        self.window.show_add_face()

    def _show(self, result: str, details: str) -> None:
        certainty = self.window.settings_tab.certainty_row.get_value()
        icon, title, text, css = {
            "match": ("object-select-symbolic", _("Recognised"), _("Howdy recognised this face."), ["success"]),
            "no-match": ("dialog-question-symbolic", _("Not recognised"), _(
                "No saved face matched in time. Try adding another face model in this lighting, or raise the "
                "certainty value in Settings (currently {:.1f}; higher is more lenient).").format(certainty), []),
            "no-models": ("avatar-default-symbolic", _("No face models"), _("There is no saved face to compare with. Add your face first."), []),
            "too-dark": ("weather-clear-night-symbolic", _("Too dark"), _(
                "The camera image is too dark. If you use an infrared camera, its IR emitter may be off; see "
                "<a href=\"{url}\">linux-enable-ir-emitter</a>. You can also lower the dark frame threshold in Settings.").format(url=IR_EMITTER_URL), []),
            "aborted": ("dialog-warning-symbolic", _("Test aborted"), _("Howdy did not run the test."), ["warning"]),
        }.get(result, ("dialog-error-symbolic", _("Test failed"), _("Something went wrong while testing."), ["error"]))
        self.result.set_icon_name(icon)
        self.result.set_title(title)
        self.result.set_description(text if result == "too-dark" else GLib.markup_escape_text(text))
        for cls in ("success", "warning", "error"):
            self.result.remove_css_class(cls)
        for cls in css:
            self.result.add_css_class(cls)
        show_details = bool(details) and result in ("aborted", "error")
        self.details.set_visible(show_details)
        self.details.set_text(details if show_details else "")
        self.add_button.set_visible(result == "no-models")
        self.again.set_visible(result != "no-models")
        self.stack.set_visible_child_name("result")
