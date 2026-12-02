Name:           howdy-gtk
Version:        2.0.0
Release:        1%{?dist}
Summary:        GTK4 configuration app for Howdy face authentication
License:        MIT
URL:            https://github.com/boltgolt/howdy
Source0:        %{name}-%{version}.tar.gz
BuildArch:      noarch

BuildRequires:  meson >= 0.61
BuildRequires:  python3-devel
BuildRequires:  systemd-rpm-macros
BuildRequires:  pkgconfig(systemd)
BuildRequires:  desktop-file-utils
BuildRequires:  libappstream-glib
BuildRequires:  python3-gobject-base

Requires:       python3-gobject
Requires:       gtk4
Requires:       libadwaita
Requires:       gstreamer1-plugins-base
Requires:       gstreamer1-plugin-gtk4
Requires:       pipewire-gstreamer
Requires:       hicolor-icon-theme
Recommends:     howdy-service

# Helper used by the authselect scriptlets of howdy-service.
%global howdy_authselect_refresh \
if [ -d /etc/authselect/custom/howdy ] && command -v authselect >/dev/null 2>&1; then \
    base="$(cat /etc/authselect/custom/howdy/.howdy-base 2>/dev/null || echo local)" \
    sh /usr/share/howdy-service/regen-profile.sh --base "$base" --gate %{_libexecdir}/howdy-gate >/dev/null 2>&1 || : \
    cur="$(authselect current --raw 2>/dev/null | cut -d' ' -f1)" \
    if [ "$cur" = "custom/howdy" ]; then authselect apply-changes >/dev/null 2>&1 || : ; fi \
fi

%description
howdy-gtk is a GTK4/libadwaita application to enroll face models, choose the
camera and manage how Howdy is used for login, screen unlock and polkit prompts.
It runs as the user and talks to the howdy-service D-Bus service on the system bus.
It is a fork of howdy-gtk from the Howdy project. The howdy-service subpackage
provides the root-side D-Bus service.

%package -n howdy-service
Summary:        Polkit-guarded D-Bus service to manage Howdy
Requires:       howdy
Requires:       python3-gobject-base
Requires:       polkit
Requires:       dbus
Recommends:     python3-opencv
Requires(post):   systemd
Requires(preun):  systemd
Requires(postun): systemd

%description -n howdy-service
Root D-Bus service (org.howdy.FaceUnlock1) that exposes a narrow, polkit-guarded
API to manage Howdy face models, configuration and PAM integration, so that
unprivileged clients such as howdy-gtk (native or Flatpak) never need root.

%prep
%autosetup -n %{name}-%{version}

%build
%meson -Dservice=true -Dapp=true
%meson_build

%install
%meson_install
install -d -m 0755 %{buildroot}%{_sysconfdir}/howdy-gtk
install -d -m 0700 %{buildroot}%{_localstatedir}/log/howdy-gtk
install -d -m 0755 %{buildroot}/run/howdy-gtk
%{?py_byte_compile:%py_byte_compile %{python3} %{buildroot}%{_prefix}/lib/howdy-service}
%{?py_byte_compile:%py_byte_compile %{python3} %{buildroot}%{_datadir}/howdy-gtk}

%check
desktop-file-validate %{buildroot}%{_datadir}/applications/org.howdy.HowdyGtk.desktop
command -v appstream-util >/dev/null && appstream-util validate-relax --nonet %{buildroot}%{_metainfodir}/org.howdy.HowdyGtk.metainfo.xml || echo "appstream-util not available, skipping metainfo validation"
cd service && %{python3} -m unittest discover -s tests

%files -n howdy-service
%license LICENSE
%{_prefix}/lib/howdy-service/
%{_libexecdir}/howdy-service
%{_unitdir}/howdy-service.service
%{_libexecdir}/howdy-gate
%{_libexecdir}/howdy-lockwatch
%{_unitdir}/howdy-lockwatch.service
%{_tmpfilesdir}/howdy-gtk.conf
%dir %attr(0755,root,root) %{_sysconfdir}/howdy-gtk
%dir %attr(0700,root,root) %{_localstatedir}/log/howdy-gtk
%ghost %dir %attr(0755,root,root) /run/howdy-gtk
%{_datadir}/dbus-1/system.d/org.howdy.FaceUnlock1.conf
%{_datadir}/dbus-1/system-services/org.howdy.FaceUnlock1.service
%{_datadir}/dbus-1/interfaces/org.howdy.FaceUnlock1.xml
%{_datadir}/polkit-1/actions/org.howdy.FaceUnlock1.policy
%{_datadir}/howdy-service/

%files
%license LICENSE
%{_bindir}/howdy-gtk
%{_datadir}/howdy-gtk/
%{_datadir}/applications/org.howdy.HowdyGtk.desktop
%{_metainfodir}/org.howdy.HowdyGtk.metainfo.xml
%{_datadir}/icons/hicolor/256x256/apps/org.howdy.HowdyGtk.png

%post -n howdy-service
%systemd_post howdy-service.service
# Fedora presets do not enable third-party units; the lock watcher must run for the unlock policy.
if [ -d /run/systemd/system ]; then
    systemd-tmpfiles --create %{_tmpfilesdir}/howdy-gtk.conf >/dev/null 2>&1 || :
fi
systemctl enable --now howdy-lockwatch.service >/dev/null 2>&1 || :
# dbus-broker/dbus-daemon only read system.d policy on reload.
if [ -d /run/systemd/system ]; then
    systemctl reload dbus-broker.service >/dev/null 2>&1 || systemctl reload dbus.service >/dev/null 2>&1 || :
fi
:

%preun -n howdy-service
%systemd_preun howdy-service.service
if [ $1 -eq 0 ]; then
    systemctl disable --now howdy-lockwatch.service >/dev/null 2>&1 || :
fi
# On erase never leave PAM pointing at pam_howdy: leave the generated profile first.
if [ $1 -eq 0 ] && command -v authselect >/dev/null 2>&1; then
    raw="$(authselect current --raw 2>/dev/null || :)"
    cur="$(echo "$raw" | cut -d" " -f1)"
    if [ "$cur" = "custom/howdy" ]; then
        base="$(cat /etc/authselect/custom/howdy/.howdy-base 2>/dev/null || echo local)"
        features=""
        for f in ${raw#"$cur"}; do
            [ "$f" = "with-howdy" ] || features="$features $f"
        done
        authselect select "$base" $features --force >/dev/null 2>&1 \
            || authselect select "$base" --force >/dev/null 2>&1 || :
    fi
fi
:

%postun -n howdy-service
%systemd_postun_with_restart howdy-service.service
%systemd_postun_with_restart howdy-lockwatch.service
if [ $1 -eq 0 ]; then
    rm -rf /etc/authselect/custom/howdy || :
    if [ -d /run/systemd/system ]; then
        systemctl reload dbus-broker.service >/dev/null 2>&1 || systemctl reload dbus.service >/dev/null 2>&1 || :
    fi
fi
:

%triggerin -n howdy-service -- authselect
%{howdy_authselect_refresh}
:

%posttrans -n howdy-service
%{howdy_authselect_refresh}
:

%changelog
* Tue Dec 01 2026 howdy-gtk packagers <noreply@example.invalid> - 2.0.0-1
- Initial package: howdy-service (D-Bus host service) and howdy-gtk (GTK4 app)
