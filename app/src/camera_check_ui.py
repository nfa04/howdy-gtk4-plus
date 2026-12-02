"""CheckCamera UI pieces: the IR-emitter hint, a result summary, settings rows and an onboarding page."""
from typing import Callable, Optional

from gi.repository import Adw, GLib, Gtk

from i18n import _

IR_EMITTER_URL = "https://github.com/EmixamPP/linux-enable-ir-emitter"
DARK_RATIO_WARN = 0.8


def emitter_hint(tool: str) -> str:
    """Pango markup telling the user what to do about an IR emitter that seems to be off."""
    if tool == "missing":
        return _("Install <a href=\"{url}\">linux-enable-ir-emitter</a> and run its configure step so your system "
                 "can switch the emitter on.").format(url=IR_EMITTER_URL)
    if tool == "configured":
        return _("linux-enable-ir-emitter is already set up, but the emitter still looks off. Try running "
                 "<tt>sudo linux-enable-ir-emitter configure</tt> again.")
    return _("linux-enable-ir-emitter is installed. Run <tt>sudo linux-enable-ir-emitter configure</tt> in a "
             "terminal to teach your system how to switch the emitter on.")


def emitter_looks_off(report: dict) -> bool:
    return bool(report.get("is_ir")) and float(report.get("dark_frame_ratio", 0.0)) > DARK_RATIO_WARN


def summary(report: dict) -> str:
    frames = int(report.get("frames", 0))
    if frames == 0:
        return _("No frames could be read from this camera.")
    return _("Brightness {brightness:.0f} of 255 · {dark:.0f}% of frames are too dark for Howdy ({frames} frames)").format(
        brightness=float(report.get("mean_brightness", 0.0)), dark=float(report.get("dark_frame_ratio", 0.0)) * 100,
        frames=frames)


def warning_text(report: dict, tool: str) -> str:
    """Markup for the warning shown under the result, "" when everything looks fine."""
    if not emitter_looks_off(report):
        return ""
    return _("Most frames from this infrared camera are dark, so Howdy cannot see your face. This usually means the "
             "infrared emitter is off.") + "\n\n" + emitter_hint(tool)


class CameraCheckRows:
    """Rows for the Settings camera group: a button row, the result and the optional emitter warning."""

    def __init__(self, window, get_path: Callable[[], str]) -> None:
        self.window = window
        self.get_path = get_path
        self.spinner = Adw.Spinner(visible=False, valign=Gtk.Align.CENTER)
        self.button = Gtk.Button(label=_("Check"), valign=Gtk.Align.CENTER)
        self.button.connect("clicked", self._on_check)
        self.check_row = Adw.ActionRow(title=_("Check camera"), subtitle_lines=0, subtitle=_(
            "Reads about a second of video to see whether the image is bright enough for Howdy."))
        self.check_row.add_suffix(self.spinner)
        self.check_row.add_suffix(self.button)
        self.check_row.set_activatable_widget(self.button)
        self.result_row = Adw.ActionRow(title=_("Result"), subtitle_lines=0, title_lines=0, visible=False)
        self.result_row.add_css_class("property")
        self.warning_row = Adw.ActionRow(title=_("The infrared emitter seems to be off"), title_lines=0,
                                         subtitle_lines=0, visible=False, css_classes=["warning"])
        self.warning_row.add_prefix(Gtk.Image(icon_name="dialog-warning-symbolic"))
        self.rows = [self.check_row, self.result_row, self.warning_row]
        self._gen = 0

    def reset(self) -> None:
        self._gen += 1
        self.result_row.set_visible(False)
        self.warning_row.set_visible(False)

    def _on_check(self, _button) -> None:
        self.reset()
        gen = self._gen
        self.button.set_sensitive(False)
        self.spinner.set_visible(True)
        self.window.video_tab.stop()

        def cb(report, err: Optional[str]) -> None:
            self.button.set_sensitive(True)
            self.spinner.set_visible(False)
            self.window._on_page_changed()
            if gen != self._gen:
                return
            if err:
                self.window.toast(err)
                return
            self.show(report)
        self.window.client.check_camera(self.get_path(), cb)

    def show(self, report: dict) -> None:
        self.result_row.set_subtitle(GLib.markup_escape_text(summary(report)))
        self.result_row.set_visible(True)
        warn = warning_text(report, self.window.status.get("ir_emitter_tool", "installed"))
        self.warning_row.set_visible(bool(warn))
        self.warning_row.set_subtitle(warn)


def build_result_widget(report: dict, tool: str) -> Gtk.Widget:
    """A box with the result summary and, if needed, the warning (used by onboarding)."""
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
    label = Gtk.Label(label=summary(report), wrap=True, xalign=0.5, justify=Gtk.Justification.CENTER,
                      css_classes=["dim-label"])
    box.append(label)
    warn = warning_text(report, tool)
    if warn:
        warning = Gtk.Label(label=warn, use_markup=True, wrap=True, xalign=0, selectable=False,
                            css_classes=["warning"])
        box.append(warning)
    return box
