"""Guided enrollment: capture a face, test it right away, and offer further captures for better recognition.

The flow pushes pages onto an Adw.NavigationView owned by a dialog (the add-face dialog or onboarding).
"""
from typing import Callable, Optional

from gi.repository import Adw, Gtk

from i18n import _
from test_dialog import RecognitionPanel

MAX_LABEL = 24
PRESETS = [_("Normal light"), _("With glasses"), _("Dim light"), _("Without glasses")]


def clean_label(text: str) -> str:
    return text.replace(",", "").strip()[:MAX_LABEL]


def pill(label: str, suggested: bool = False) -> Gtk.Button:
    button = Gtk.Button(label=label, halign=Gtk.Align.CENTER, css_classes=["pill"])
    if suggested:
        button.add_css_class("suggested-action")
    return button


class EnrollFlow:
    def __init__(self, window, dialog: Adw.Dialog, nav: Adw.NavigationView, user: str, taken: list,
                 on_finish: Callable[[int], None], intro: str = "", extra_intro: str = "") -> None:
        """user: "" = caller. taken: labels that already exist. on_finish(added_count) when the user is done."""
        self.window, self.dialog, self.nav, self.user = window, dialog, nav, user
        self.labels = list(taken)
        self.on_finish = on_finish
        self.intro = intro or _("Look straight at the camera when you start the scan.")
        self.extra_intro = extra_intro
        self.added = 0
        self.panel: Optional[RecognitionPanel] = None

    # pages

    def _page(self, title: str, child: Gtk.Widget, can_pop: bool = False) -> Adw.NavigationPage:
        scroll = Gtk.ScrolledWindow(child=Adw.Clamp(child=child, maximum_size=480),
                                    hscrollbar_policy=Gtk.PolicyType.NEVER, propagate_natural_height=True)
        view = Adw.ToolbarView(content=scroll)
        view.add_top_bar(Adw.HeaderBar(show_back_button=can_pop))
        page = Adw.NavigationPage.new(view, title)
        page.set_can_pop(can_pop)
        return page

    def _suggestion(self) -> str:
        return next((p for p in PRESETS if p not in self.labels), "")

    def start(self) -> None:
        self.nav.push(self._form_page(first=True))

    def _form_page(self, first: bool) -> Adw.NavigationPage:
        entry = Adw.EntryRow(title=_("Label"), text=self._suggestion() or _("Face model"))
        entry.set_max_length(MAX_LABEL)
        start = pill(_("Start scan"), True)

        def changed(_e) -> None:
            cleaned = entry.get_text().replace(",", "")
            if cleaned != entry.get_text():
                entry.set_text(cleaned)
                entry.set_position(-1)
            start.set_sensitive(bool(cleaned.strip()))
        entry.connect("changed", changed)

        def go(*_a) -> None:
            label = clean_label(entry.get_text())
            if label:
                self._scan(label)
        entry.connect("entry-activated", go)
        start.connect("clicked", go)

        group = Adw.PreferencesGroup(description=_("Choose a name to tell your face models apart."))
        group.add(entry)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18, margin_top=12, margin_bottom=24,
                      margin_start=12, margin_end=12)
        title = Gtk.Label(label=_("Add face") if first else _("Add another face"), css_classes=["title-2"], wrap=True)
        text = self.intro if first else _(
            "Recognition works best with a few models, one for each way you look: different lighting, with or "
            "without glasses. Pick a suggestion or type your own label.")
        box.append(title)
        box.append(Gtk.Label(label=text, wrap=True, xalign=0.5, justify=Gtk.Justification.CENTER))
        if self.extra_intro and first:
            box.append(Gtk.Label(label=self.extra_intro, wrap=True, use_markup=True, xalign=0.5,
                                 justify=Gtk.Justification.CENTER))
        flow = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, homogeneous=False, column_spacing=6, row_spacing=6,
                           max_children_per_line=4, halign=Gtk.Align.CENTER)
        for preset in PRESETS:
            chip = Gtk.Button(label=preset, css_classes=["pill", "caption"], sensitive=preset not in self.labels)
            chip.connect("clicked", lambda _b, p=preset: (entry.set_text(p), entry.set_position(-1)))
            flow.append(chip)
        box.append(flow)
        box.append(group)
        box.append(start)
        if not first:
            done = Gtk.Button(label=_("Done"), halign=Gtk.Align.CENTER, css_classes=["flat"])
            done.connect("clicked", lambda _b: self.on_finish(self.added))
            box.append(done)
        page = self._page(_("Add face"), box)
        page.connect("shown", lambda _p: entry.grab_focus())
        return page

    def _scan(self, label: str) -> None:
        self.window.video_tab.stop()
        spinner = Adw.StatusPage(title=_("Look directly at the camera"),
                                 description=_("Keep still for a few seconds."),
                                 child=Adw.Spinner(width_request=48, height_request=48, halign=Gtk.Align.CENTER))
        self.nav.push(self._page(_("Scanning"), spinner))
        self.dialog.set_can_close(False)

        def done(_res, err: Optional[str]) -> None:
            self.dialog.set_can_close(True)
            if err:
                self.nav.pop()
                self.window.toast(err)
                return
            self.added += 1
            self.labels.append(label)
            self._result_page(label)
        self.window.client.add_model(self.user, label, done)

    def _result_page(self, label: str) -> None:
        panel = RecognitionPanel(self.window, self.user)
        self.panel = panel
        add_more = pill(_("Add another for better recognition"), False)
        add_more.connect("clicked", lambda _b: self.nav.push(self._form_page(first=False)))
        again = pill(_("Test again"))
        again.connect("clicked", lambda _b: (self.dialog.set_can_close(False), panel.start()))
        finish = pill(_("Done"), True)
        finish.connect("clicked", lambda _b: self.on_finish(self.added))
        hint = Gtk.Label(wrap=True, xalign=0.5, justify=Gtk.Justification.CENTER, css_classes=["dim-label"], visible=False)
        for widget in (hint, add_more, again, finish):
            panel.actions.append(widget)

        def on_result(result: str) -> None:
            self.dialog.set_can_close(True)
            if result == "match":
                hint.set_visible(False)
                add_more.remove_css_class("suggested-action")
                finish.add_css_class("suggested-action")
            else:
                if result == "no-match":
                    hint.set_label(_("Your new face was saved but did not match in this test. Another model in "
                                     "the same conditions usually helps."))
                    hint.set_visible(True)
                    add_more.add_css_class("suggested-action")
                    finish.remove_css_class("suggested-action")
                else:
                    hint.set_visible(False)
            again.set_visible(result != "match")
        panel.on_result = on_result
        self.nav.push(self._page(_("Check"), panel))
        self.dialog.set_can_close(False)
        panel.start()
