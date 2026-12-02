"""Main window: header, banners and the three tabs."""
import os
from typing import Optional

from gi.repository import Adw, Gio, GLib, GObject, Gtk

from client import Client
from i18n import _
from tab_activity import ActivityTab
from tab_models import ModelsTab
from tab_settings import SettingsTab
from tab_video import VideoTab

UPSTREAM_URL = "https://github.com/boltgolt/howdy"

INSTALL_HINTS = {
    "fedora": "sudo dnf install howdy-service",
    "debian": "sudo apt install howdy-service",
    "ubuntu": "sudo apt install howdy-service",
    "arch": "your AUR helper: howdy-service",
    "suse": "sudo zypper install howdy-service",
}


def service_hint() -> str:
    """Return a hint on how to install the host service, tailored to the distribution."""
    base = _("The Howdy service is not available. Install the howdy-service package on your computer")
    ids = []
    try:
        with open("/etc/os-release") as f:
            for line in f:
                key, _sep, value = line.partition("=")
                if key in ("ID", "ID_LIKE"):
                    ids += value.strip().strip('"').split()
    except OSError:
        pass
    for distro in ids:
        if distro in INSTALL_HINTS and not os.path.exists("/.flatpak-info"):
            return f"{base} ({INSTALL_HINTS[distro]})."
    return base + "."


class MainWindow(Adw.ApplicationWindow):
    def __init__(self, app: Adw.Application, force_onboarding: bool = False, page: str = "") -> None:
        super().__init__(application=app, title="Howdy", default_width=640, default_height=720)
        self.set_size_request(360, 294)
        self.client = Client()
        self.status: dict = {}
        self.caller = ""
        self.onboarding = None
        self._auto_onboarding_pending = not force_onboarding
        self._have_models: Optional[bool] = None
        self._toast = None
        self.test_dialog = None

        self.models_tab = ModelsTab(self)
        self.video_tab = VideoTab(self)
        self.settings_tab = SettingsTab(self)
        self.activity_tab = ActivityTab(self)

        self.stack = Adw.ViewStack()
        self.stack.add_titled_with_icon(self.models_tab, "models", _("Models"), "avatar-default-symbolic")
        self.stack.add_titled_with_icon(self.video_tab, "video", _("Video"), "camera-video-symbolic")
        self.stack.add_titled_with_icon(self.settings_tab, "settings", _("Settings"), "emblem-system-symbolic")
        self.stack.add_titled_with_icon(self.activity_tab, "activity", _("Activity"), "document-open-recent-symbolic")
        self.stack.connect("notify::visible-child", self._on_page_changed)

        switcher = Adw.ViewSwitcher(policy=Adw.ViewSwitcherPolicy.WIDE, stack=self.stack)
        switcher_bar = Adw.ViewSwitcherBar(stack=self.stack)
        header = Adw.HeaderBar(title_widget=switcher)

        menu = Gio.Menu()
        menu.append(_("Set up face unlock…"), "win.onboarding")
        menu.append(_("About Howdy"), "win.about")
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu, primary=True,
                                       tooltip_text=_("Main menu")))

        self.banner_service = Adw.Banner(title=service_hint())
        self.banner_dlib = Adw.Banner(title=_(
            "Howdy's face recognition data files are missing. Reinstall the howdy package from your distribution."))
        self.banner_models = Adw.Banner(title=_("You have not set up face unlock yet."), button_label=_("Set up"))
        self.banner_models.connect("button-clicked", lambda _b: self.open_onboarding())

        toolbar = Adw.ToolbarView(content=self.stack)
        toolbar.add_top_bar(header)
        for banner in (self.banner_service, self.banner_dlib, self.banner_models):
            toolbar.add_top_bar(banner)
        toolbar.add_bottom_bar(switcher_bar)

        self.toast_overlay = Adw.ToastOverlay(child=toolbar)
        self.set_content(self.toast_overlay)

        breakpoint_ = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 550sp"))
        breakpoint_.add_setter(switcher_bar, "reveal", True)
        no_widget = GObject.Value()
        no_widget.init(Gtk.Widget)
        no_widget.set_object(None)
        breakpoint_.add_setter(header, "title-widget", no_widget)
        self.add_breakpoint(breakpoint_)

        for name, handler in (("onboarding", lambda *a: self.open_onboarding()), ("about", lambda *a: self.show_about())):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", handler)
            self.add_action(action)

        self.connect("close-request", self._on_close)
        self.client.connect("changed", self._on_changed)
        self.client.connect("availability", lambda _c, _a: self.refresh_all())

        self.refresh_all()
        if force_onboarding:
            GLib.idle_add(self.open_onboarding)
        if page in ("models", "video", "settings", "activity"):
            self.stack.set_visible_child_name(page)

    def toast(self, message: str) -> None:
        """Show a final-result toast, replacing the previous one instead of queueing behind it."""
        if self._toast is not None:
            self._toast.dismiss()
        self._toast = Adw.Toast(title=message, timeout=4)
        self.toast_overlay.add_toast(self._toast)

    def refresh_all(self) -> None:
        self.refresh_status(lambda: (self.models_tab.reload(), self.settings_tab.reload()))

    def refresh_status(self, done=None) -> None:
        def cb(status, err):
            self.status = status or {}
            self.caller = self.status.get("caller", "")
            ok = err is None
            self.banner_service.set_revealed(not ok)
            self.banner_dlib.set_revealed(ok and not self.status.get("dlib_data_present", True))
            self.stack.set_sensitive(ok)
            if not ok:
                self._have_models = None
                self.banner_models.set_revealed(False)
            self.video_tab.on_status(self.status)
            self.settings_tab.on_status(self.status)
            self.activity_tab.on_status(self.status)
            if ok and done:
                done()
        self.client.get_status(cb)

    def on_own_models(self, count: int) -> None:
        """Called by the models tab after loading the models of the calling user."""
        self._have_models = count > 0
        self.banner_models.set_revealed(count == 0)
        if count == 0 and self._auto_onboarding_pending:
            self._auto_onboarding_pending = False
            self.open_onboarding()

    def _on_changed(self, _client, what: str) -> None:
        if what == "models":
            self.models_tab.reload()
        elif what == "policy":
            self.settings_tab.reload_policy()

        elif what == "activity":
            self.activity_tab.on_changed()
        else:
            self.refresh_status(lambda: self.settings_tab.reload(only_if_clean=True))

    def _on_page_changed(self, *_args) -> None:
        if self.stack.get_visible_child_name() == "video":
            self.video_tab.start()
        else:
            self.video_tab.stop()

    def _on_close(self, _win) -> bool:
        self.video_tab.stop()
        return False

    def open_test_recognition(self, user: str = "") -> None:
        """Open the face test dialog (user "" = the calling user) and start it."""
        from test_dialog import TestRecognitionDialog
        if self.test_dialog is not None or not self.client.available:
            return
        self.test_dialog = TestRecognitionDialog(self, user)
        self.test_dialog.present(self)
        self.test_dialog.start()

    def on_test_closed(self) -> None:
        self.test_dialog = None
        self._on_page_changed()

    def show_add_face(self) -> None:
        self.stack.set_visible_child_name("models")
        self.models_tab.add_face()

    def open_onboarding(self) -> None:
        from onboarding import OnboardingDialog
        if self.onboarding is not None or not self.client.available:
            if not self.client.available:
                self.toast(_("The Howdy service is not available."))
            return
        self.video_tab.stop()
        self.onboarding = OnboardingDialog(self)
        self.onboarding.connect("closed", self._on_onboarding_closed)
        self.onboarding.present(self)

    def _on_onboarding_closed(self, _dialog) -> None:
        self.onboarding = None
        self._on_page_changed()
        self.refresh_all()

    def show_about(self) -> None:
        about = Adw.AboutDialog(
            application_name="Howdy",
            application_icon="org.howdy.HowdyGtk",
            developer_name="Howdy contributors",
            version=self.status.get("howdy_version", ""),
            comments=_("Facial authentication for Linux"),
            website=UPSTREAM_URL,
            issue_url=UPSTREAM_URL + "/issues",
            license_type=Gtk.License.MIT_X11,
            copyright="© 2018 boltgolt",
        )
        about.add_link(_("Original howdy-gtk by boltgolt"), UPSTREAM_URL)
        about.add_credit_section(_("Based on howdy-gtk by boltgolt"), ["boltgolt https://github.com/boltgolt"])
        about.present(self)
