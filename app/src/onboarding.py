"""First-run setup guide: camera, face scan, certainty and system integration."""
import os
from typing import Optional

from gi.repository import Adw, Gdk, GLib, Gtk

from camera_check_ui import build_result_widget, emitter_looks_off
from enroll import EnrollFlow
from i18n import _

IR_EMITTER_URL = "https://github.com/EmixamPP/linux-enable-ir-emitter"
HERE = os.path.dirname(os.path.abspath(__file__))

# Same presets as upstream howdy-gtk
PRESETS = [
    ("fast", "4.2", _("Fast"), _("Allows more fuzzy matches, but speeds up the scanning process greatly.")),
    ("balanced", "3.5", _("Balanced"), _("Still relatively quick detection, but might not log you in when further away.")),
    ("secure", "2.2", _("Secure"), _("The slightly safer option, but will take much longer to authenticate you.")),
]


def pill_button(label: str, suggested: bool = True) -> Gtk.Button:
    button = Gtk.Button(label=label, halign=Gtk.Align.CENTER)
    button.add_css_class("pill")
    if suggested:
        button.add_css_class("suggested-action")
    return button


class OnboardingDialog(Adw.Dialog):
    def __init__(self, window) -> None:
        super().__init__(title=_("Set up face unlock"), content_width=480, content_height=600)
        self.window = window
        self.client = window.client
        self.status = window.status
        self.camera_path = ""
        self.camera_is_ir = False
        self.camera_checks: list = []

        self.nav = Adw.NavigationView()
        self.toasts = Adw.ToastOverlay(child=self.nav)
        self.set_child(self.toasts)
        self.nav.add(self._welcome_page())

    def toast(self, message: str) -> None:
        self.toasts.add_toast(Adw.Toast(title=message, timeout=5))

    def _page(self, title: str, child: Gtk.Widget, can_pop: bool = True) -> Adw.NavigationPage:
        view = Adw.ToolbarView(content=Gtk.ScrolledWindow(child=Adw.Clamp(child=child, maximum_size=480),
                                                          hscrollbar_policy=Gtk.PolicyType.NEVER))
        view.add_top_bar(Adw.HeaderBar())
        page = Adw.NavigationPage.new(view, title)
        page.set_can_pop(can_pop)
        return page

    def _column(self, *children: Gtk.Widget) -> Gtk.Box:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18, margin_top=6, margin_bottom=24,
                      margin_start=12, margin_end=12)
        for child in children:
            box.append(child)
        return box

    # Welcome

    def _welcome_page(self) -> Adw.NavigationPage:
        has_data = self.status.get("dlib_data_present", True)
        description = _("This guide helps you choose your camera, scan your face and decide how strict matching should be.")
        if not has_data:
            description += "\n\n" + _("Howdy's face recognition data files are missing. Reinstall the howdy package from your distribution, then open this guide again.")
        status = Adw.StatusPage(title=_("Welcome to Howdy"), description=GLib.markup_escape_text(description))
        try:
            status.set_paintable(Gdk.Texture.new_from_filename(os.path.join(HERE, "logo.png")))
        except GLib.Error:
            status.set_icon_name("camera-web-symbolic")
        start = pill_button(_("Get started"))
        start.set_sensitive(has_data)
        start.connect("clicked", lambda _b: self._go_camera())
        status.set_child(start)
        return self._page(_("Welcome"), status, can_pop=False)

    # Camera

    def _go_camera(self) -> None:
        self.cam_stack = Gtk.Stack()
        busy = Adw.StatusPage(title=_("Looking for cameras…"), description=_("Testing your cameras can take a few seconds."),
                              child=Adw.Spinner(width_request=48, height_request=48, halign=Gtk.Align.CENTER))
        self.cam_list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        self.cam_stack.add_named(busy, "busy")
        self.cam_stack.add_named(self.cam_list_box, "list")
        intro = Gtk.Label(wrap=True, xalign=0, label=_(
            "Howdy checks your cameras automatically. Pick the one to use for recognition. An infrared camera is recommended."))
        self.cam_continue = pill_button(_("Continue"))
        self.cam_continue.set_sensitive(False)
        self.cam_continue.connect("clicked", self._on_camera_chosen)
        self.cam_rescan = Gtk.Button(label=_("Scan again"), halign=Gtk.Align.CENTER, css_classes=["flat"])
        self.cam_rescan.connect("clicked", lambda _b: self._scan_cameras())
        page = self._page(_("Camera"), self._column(intro, self.cam_stack, self.cam_continue, self.cam_rescan))
        self.nav.push(page)
        self._scan_cameras()

    def _scan_cameras(self) -> None:
        self.cam_stack.set_visible_child_name("busy")
        self.cam_continue.set_sensitive(False)
        self.cam_rescan.set_sensitive(False)
        self.client.list_cameras(True, self._on_cameras)

    def _on_cameras(self, cameras, err: Optional[str]) -> None:
        self.cam_rescan.set_sensitive(True)
        child = self.cam_list_box.get_first_child()
        while child:
            self.cam_list_box.remove(child)
            child = self.cam_list_box.get_first_child()
        self.camera_checks = []
        if err or not cameras:
            if err:
                self.toast(err)
            self.cam_list_box.append(Adw.StatusPage(
                icon_name="camera-disabled-symbolic", title=_("No cameras found"),
                description=_("Connect a camera and scan again."), css_classes=["compact"]))
            self.cam_stack.set_visible_child_name("list")
            return
        cameras = sorted(cameras, key=lambda c: not c[2])
        group = Adw.PreferencesGroup()
        first: Optional[Gtk.CheckButton] = None
        for path, name, is_ir in cameras:
            check = Gtk.CheckButton(valign=Gtk.Align.CENTER, group=first)
            first = first or check
            row = Adw.ActionRow(title=GLib.markup_escape_text(name), subtitle=GLib.markup_escape_text(path),
                                activatable_widget=check)
            row.add_prefix(check)
            if is_ir:
                badge = Gtk.Label(label=_("Infrared"), valign=Gtk.Align.CENTER, css_classes=["caption", "accent"])
                row.add_suffix(badge)
            group.add(row)
            self.camera_checks.append((check, path, is_ir))
        self.cam_list_box.append(group)
        self.camera_checks[0][0].set_active(True)
        self.cam_continue.set_sensitive(True)
        self.cam_stack.set_visible_child_name("list")

    def _on_camera_chosen(self, _button) -> None:
        for check, path, is_ir in self.camera_checks:
            if check.get_active():
                self.camera_path, self.camera_is_ir = path, is_ir
        if not self.camera_path:
            return
        self.cam_continue.set_sensitive(False)

        def cb(_res, err):
            self.cam_continue.set_sensitive(True)
            if err:
                self.toast(err)
            else:
                self._go_camera_check()
        self.client.set_config({"device_path": self.camera_path}, cb)

    # Camera check

    def _go_camera_check(self) -> None:
        self.check_status = Adw.StatusPage(
            icon_name="camera-web-symbolic", title=_("Checking the camera…"),
            description=_("Howdy reads a second of video to see whether the image is bright enough."),
            child=Adw.Spinner(width_request=48, height_request=48, halign=Gtk.Align.CENTER))
        self.nav.push(self._page(_("Camera check"), self.check_status, can_pop=False))
        self.window.video_tab.stop()
        self.set_can_close(False)

        def cb(report, err: Optional[str]) -> None:
            self.set_can_close(True)
            if err:
                self.toast(err)
                self._go_enroll()
                return
            looks_off = emitter_looks_off(report)
            self.check_status.set_icon_name("dialog-warning-symbolic" if looks_off else "object-select-symbolic")
            self.check_status.set_title(_("The infrared emitter seems to be off") if looks_off else _("The camera works"))
            self.check_status.set_description("")
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
            box.append(build_result_widget(report, self.status.get("ir_emitter_tool", "installed")))
            button = pill_button(_("Continue anyway") if looks_off else _("Continue"))
            button.connect("clicked", lambda _b: self._go_enroll())
            box.append(button)
            self.check_status.set_child(box)
        self.client.check_camera(self.camera_path, cb)

    # Enrol

    def _go_enroll(self) -> None:
        extra = ""
        if self.camera_is_ir:
            extra = _("If the infrared emitter does not light up during the scan, see <a href=\"{url}\">linux-enable-ir-emitter</a>.").format(url=IR_EMITTER_URL)
        flow = EnrollFlow(self.window, self, self.nav, "", [], lambda added: self._go_certainty(),
                          intro=_("Howdy saves a model of your face to recognise you. Look straight at the camera when you start the scan."),
                          extra_intro=extra)
        flow.start()

    # Certainty

    def _go_certainty(self) -> None:
        group = Adw.PreferencesGroup()
        self.preset_checks = []
        first: Optional[Gtk.CheckButton] = None
        for key, value, title, subtitle in PRESETS:
            check = Gtk.CheckButton(valign=Gtk.Align.CENTER, group=first, active=key == "balanced")
            first = first or check
            row = Adw.ActionRow(title=title, subtitle=subtitle, activatable_widget=check, subtitle_lines=0)
            row.add_prefix(check)
            group.add(row)
            self.preset_checks.append((check, value))
        intro = Gtk.Label(wrap=True, xalign=0, label=_(
            "Because of changes in angles, distance and other factors, a face match is never exactly the same as the stored face model. Choose how strict Howdy should be."))
        button = pill_button(_("Continue"))
        button.connect("clicked", self._on_certainty_chosen)
        self.nav.push(self._page(_("Strictness"), self._column(intro, group, button), can_pop=False))

    def _on_certainty_chosen(self, button) -> None:
        value = next(v for c, v in self.preset_checks if c.get_active())
        button.set_sensitive(False)

        def cb(_res, err):
            if err:
                self.toast(err)
            self._go_pam()
        self.client.set_config({"certainty": value}, cb)

    # System integration

    def _go_pam(self) -> None:
        manageable = self.status.get("pam_manageable", False) and not self.status.get("pam_blocked_reason")
        status = Adw.StatusPage(icon_name="system-lock-screen-symbolic", title=_("Use your face to log in and unlock"))
        enable = pill_button(_("Enable"))
        skip = Gtk.Button(label=_("Skip for now") if manageable else _("Continue"), halign=Gtk.Align.CENTER, css_classes=["flat"])
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        if manageable:
            status.set_description(_("Allow Howdy to be used for login, screen unlock and administrator prompts. You can change this later in Settings."))
            box.append(enable)
        else:
            reason = self.status.get("pam_blocked_reason")
            if reason:
                status.set_description(_("This cannot be enabled automatically right now (blocked by: {}). You can change this later in Settings.").format(GLib.markup_escape_text(reason)))
            else:
                status.set_description(_("Automatic setup is not supported on this system. Add the two lines “auth [success=ignore default=1] pam_exec.so quiet /usr/libexec/howdy-gate” and “auth [success=end default=ignore] pam_howdy.so” (in this order) to your PAM configuration yourself; see Settings for details."))
        box.append(skip)
        status.set_child(box)
        enable.connect("clicked", self._on_enable_pam)
        skip.connect("clicked", lambda _b: self._go_done(False))
        self.nav.push(self._page(_("System integration"), status, can_pop=False))

    def _on_enable_pam(self, button) -> None:
        button.set_sensitive(False)

        def cb(_res, err):
            button.set_sensitive(True)
            if err:
                self.toast(err)
            else:
                self._go_done(True)
        self.client.set_pam_enabled(True, cb)

    # Done

    def _go_done(self, enabled: bool) -> None:
        if enabled:
            text = _("Howdy is now active on this computer. Try something you would normally type your password for, like running a command with sudo.")
        else:
            text = _("Your face is saved. Face login is not enabled yet; you can turn it on in Settings.")
        status = Adw.StatusPage(icon_name="object-select-symbolic", title=_("Setup is done"), description=text)
        finish = pill_button(_("Finish"))
        finish.connect("clicked", lambda _b: self.close())
        status.set_child(finish)
        self.nav.push(self._page(_("Done"), status, can_pop=False))
