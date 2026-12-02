# howdy-gtk (GTK4 fork)

A GTK4/libadwaita port of `howdy-gtk` from [boltgolt/howdy](https://github.com/boltgolt/howdy)
(MIT, see `LICENSE`; original work (c) 2018 boltgolt), reworked so the app runs **unprivileged**
(native or Flatpak) and a small root service does the privileged work.

One repo, two installables:

| Package | What | Needs root |
|---|---|---|
| `howdy-service` | polkit-guarded D-Bus service `org.howdy.FaceUnlock1` on the system bus | yes (native package only) |
| `howdy-gtk` | GTK4 app (models, camera, settings, onboarding) | no (native or Flatpak) |

## Architecture

- `app/` talks to `service/` over the system bus; the contract is `data/org.howdy.FaceUnlock1.xml`.
- The service is D-Bus/systemd-activated, exits after 60 s idle, and calls the `howdy` CLI with argv lists only (never a shell).
- Every method is authorised through polkit; the caller identity comes from the bus connection, not from the client.
- PAM wiring is done by a detected backend: `authselect` (generated `custom/howdy` profile), `pam-auth-update`, or manual (read-only).
- Details: `docs/ARCHITECTURE.md`.

## Install on Fedora

Prerequisite: Howdy itself (`dnf install howdy`).

```sh
packaging/fedora/build-rpm.sh          # needs rpm-build, meson, python3-devel, libappstream-glib, ...
sudo dnf install _rpm/RPMS/noarch/howdy-service-*.rpm _rpm/RPMS/noarch/howdy-gtk-*.rpm
```

`build-rpm.sh` packs the working tree (uncommitted changes included) and builds into `_rpm/`
(override with `HOWDY_RPM_TOPDIR`; rpmbuild cannot handle spaces in the path). Then start
`howdy-gtk`; enabling face unlock in the app switches authselect to `custom/howdy` and turns on
`with-howdy`. Uninstalling `howdy-service` switches authselect back to the base profile without `with-howdy`.

## Other distributions

```sh
meson setup _build --prefix=/usr -Dservice=true -Dapp=true
sudo meson install -C _build
sudo systemctl reload dbus        # or dbus-broker, so the bus policy is picked up
```

- `-Dservice=false` / `-Dapp=false` install only one half.
- Debian/Ubuntu: add `-Dpam_auth_update=true` (installs `/usr/share/pam-configs/howdy`, used by `pam-auth-update`).
- Service dependencies: `howdy`, PyGObject (`python3-gi`), polkit, D-Bus; optional `python3-opencv` for IR camera probing.
- App dependencies: PyGObject, GTK 4, libadwaita; for the video preview GStreamer `pipewiresrc` + `gtk4paintablesink`.
- Non-`/usr` prefixes: the PAM helper path in `pam_backends.py` assumes `/usr/share/howdy-service/`.

## Flatpak (app only)

```sh
flatpak-builder --user --install --force-clean build-dir flatpak/org.howdy.HowdyGtk.yml
flatpak run org.howdy.HowdyGtk
```

The host must have `howdy-service` installed. The sandbox only gets Wayland/X11, DRI, IPC and
`--system-talk-name=org.howdy.FaceUnlock1`; the camera preview uses the Camera portal.
Runtime `org.gnome.Platform//50` already contains `gtk4paintablesink` and `pipewiresrc`.

## Security model

Polkit actions (`data/org.howdy.FaceUnlock1.policy`), active local sessions only:

| Action | Used for | Authentication |
|---|---|---|
| `org.howdy.FaceUnlock1.manage-own` | add/remove/clear own face models | own password (retained) |
| `org.howdy.FaceUnlock1.manage-others` | models of, or recognition test for, other users | admin (retained) |
| `org.howdy.FaceUnlock1.configure` | change settings, enable/disable PAM integration | admin (retained) |
| `org.howdy.FaceUnlock1.verify` | PAM wiring test via a real polkit prompt | own password (never retained) |

Read-only calls (status, own model list, camera list, config, own recognition test) need no authentication.
Config keys are whitelisted and validated strictly before anything is written. Remote or inactive
sessions are denied.

## Unlock policy (face unlock "cooldown")

Face recognition is only *attempted* when the policy allows it; otherwise PAM falls through to
fingerprint/password. Settings > Security in the app edits `/etc/howdy-gtk/policy.ini`
(`[policy]`; `GetPolicy`/`SetPolicy` over D-Bus, polkit `configure`):

| Key | Default | Meaning |
|---|---|---|
| `require_password_after_boot` | true | no face until the user has had a session this boot (also unlocks the keyring) |
| `face_window_minutes` | 60 | lock screen only: face allowed this long after the screen locked; 0 = no limit (max 1440) |
| `allow_login_screen` / `allow_lock_screen` | false / true | GDM greeter / unlocking a locked session |
| `allow_sudo` / `allow_polkit` / `allow_other` | true | `sudo`, `sudo-i` / `polkit-1` / anything else (su, run0, ...) |

Decision order (`howdy-gate`, a PAM `pam_exec` line placed directly before `pam_howdy`; exit 0 = try face):
1. **Place** from `PAM_SERVICE`: `gdm-password` is "lock" if the user has a locked session, else "login"; `sudo`/`sudo-i` = sudo; `polkit-1` = polkit; else other. Place switched off: deny (`place-disabled`).
2. **After boot**: if `require_password_after_boot` and the user has had no session yet this boot: deny (`after-boot`). Since face was denied for that first authentication, the first session of a boot was opened with a password or fingerprint.
3. **Window** (lock place only): locked for longer than `face_window_minutes`: deny (`window-expired`). sudo, polkit and other are governed only by their switch and the after-boot rule; the window is about the lock screen.
4. Anything unexpected (unreadable policy or state, unknown user, timeout > 200 ms): deny. The gate fails closed and never blocks PAM.

`howdy-lockwatch` (systemd unit, enabled by the RPM) follows logind (`SessionNew`/`SessionRemoved`,
`LockedHint`, no polling) and writes `/run/howdy-gtk/state/<uid>.json` (tmpfs, so a reboot resets it;
state from another boot id is ignored). Each gate decision is appended to `/var/log/howdy-gtk/gate.jsonl`
(rotated at 1 MiB); a logging failure never changes the decision.

Limitations:
- Autologin (and passwordless/key-based sessions such as ssh keys) start a session without a password, so they also set the "had a session" marker.
- Needs the gate line in the PAM stack: authselect and pam-auth-update setups add it; with manual PAM add both lines, in this order:
  `auth [success=ignore default=1] pam_exec.so quiet /usr/libexec/howdy-gate` then `auth [success=end default=ignore] pam_howdy.so`.
- SELinux enforcing: a draft policy module is in `packaging/selinux/` (untested, not packaged). Check `ausearch -m avc`.
- If the gate is missing from PAM or not installed the app shows "Gate not installed" and, with the gate line absent, face unlock is not time limited.

## Migrating from hand-edited PAM

If you wired Howdy by hand before using this:

- Remove `pam_howdy.so` lines you added to `/etc/pam.d/sudo` (and other files) so the service is the single owner of the PAM setup.
- If `/etc/pam.d/gdm-password` is a copy of `/usr/lib/pam.d/gdm-password` with a Howdy line added, delete the override.
- Then enable face unlock from the app (or `SetPamEnabled(true)`); with authselect it adds `pam_howdy.so` to `system-auth`/`password-auth`.
- Face unlock is skipped when `with-pam-u2f-2fa` is enabled (a sufficient module would bypass the second factor).

## Uninstall

```sh
sudo dnf remove howdy-gtk howdy-service
```

`howdy-service` removal restores the base authselect profile (features kept, `with-howdy` dropped) and
deletes `/etc/authselect/custom/howdy`. Models in `/etc/howdy/models` belong to Howdy and are left alone.

## Development

```sh
cd service && python3 -m unittest discover -s tests -v     # service tests
python3 -m howdy_service --session                          # fake backend on the session bus (run from service/)
```
