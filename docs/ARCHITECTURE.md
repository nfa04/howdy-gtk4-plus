# howdy-gtk4 — architecture

Fork of upstream `howdy-gtk` (boltgolt/howdy@d4b4b77, imported in the first commit) ported to
GTK4 + libadwaita, made portable (Flatpak) and unprivileged.

```
 app/  howdy-gtk (GTK4/libadwaita, Python, runs as the user, Flatpak or native)
        │  system D-Bus  org.howdy.FaceUnlock1  (data/org.howdy.FaceUnlock1.xml = the contract)
        ▼
 service/  howdy-service (Python, root, D-Bus-activated via systemd, exits after 60 s idle)
        ├─ polkit check per method (data/org.howdy.FaceUnlock1.policy)
        ├─ howdy CLI (argv lists, never a shell)
        └─ PAM backend: authselect | pam-auth-update | manual
```

## IDs
- D-Bus name / object / interface: `org.howdy.FaceUnlock1`, `/org/howdy/FaceUnlock1`
- Polkit actions: `org.howdy.FaceUnlock1.manage-own` (auth_self_keep),
  `org.howdy.FaceUnlock1.manage-others` (auth_admin_keep), `org.howdy.FaceUnlock1.configure`
  (auth_admin_keep), `org.howdy.FaceUnlock1.verify` (auth_self).
- App ID: `org.howdy.HowdyGtk` (rename before publishing to Flathub to a domain you own).

## Host facts (Fedora 45 Copr build of Howdy 3.0.0; other distros may differ — detect, don't hardcode)
- CLI `/usr/bin/howdy`; **every command needs root**. `howdy [-U USER] [--plain] [-y] cmd [args]`.
- `howdy -U u --plain list` prints `id,YYYY-mm-dd HH:MM:SS,label` per line; non-zero/no lines if no models.
- `howdy -U u -y add <label>`; label ≤ 24 chars, commas stripped. `howdy -U u -y remove <id>`, `howdy -U u -y clear`.
- `howdy set <key> <value>` rewrites the line starting with `<key> ` in config.ini (any section).
  Values MUST be validated (no newlines/whitespace injection).
- Config `/etc/howdy/config.ini`; models `/etc/howdy/models/<user>.dat` (JSON, keep 0644);
  dlib data `/usr/share/howdy/dlib-data` on Fedora (upstream default `/usr/share/dlib-data`).
  Find paths by importing nothing from howdy; probe known locations, or read `paths.py` next to the CLI.
- `howdy version` works as root.

## PAM backends
1. **authselect** (if `authselect current --raw` succeeds): custom profile `custom/howdy` generated from
   `default/<current base or local>` by `service/data/authselect/regen-profile.sh` (idempotent). Inserts into
   `system-auth` and `password-auth`, directly after the `pam_faillock.so preauth` line:
   `auth        sufficient                                   pam_howdy.so {include if "with-howdy"}`
   but excluded when `with-pam-u2f-2fa` is enabled (a sufficient module would bypass the 2nd factor).
   Enable: select `custom/howdy` preserving existing features, then `authselect enable-feature with-howdy`.
   Disable: `authselect disable-feature with-howdy`.
2. **pam-auth-update** (Debian/Ubuntu, if `/usr/sbin/pam-auth-update` exists): profile
   `/usr/share/pam-configs/howdy`; `pam-auth-update --package --enable howdy` / `--remove howdy`.
3. **manual**: read-only detection (grep `pam_howdy` in /etc/pam.d, /usr/lib/pam.d); SetPamEnabled → Unsupported.

## UI (fork of howdy-gtk tabs)
Adw.ApplicationWindow + Adw.ViewStack/ViewSwitcher: **Models**, **Video**, **Settings**; About via Adw.AboutDialog
(credit boltgolt/howdy). Onboarding (first run when no models) as an Adw.Dialog/NavigationView: camera scan
(ListCameras probe=true) → pick IR cam → enroll → certainty preset → enable PAM.
Video preview: xdg-desktop-portal Camera → PipeWire → GStreamer `pipewiresrc ! gtk4paintablesink`; hide gracefully
if unavailable. Dropped from upstream: authsticky.py (X11-only), elevate, dlib download step (service reports
`dlib_data_present`).
