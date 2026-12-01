# Roadmap

## 1. Face unlock policy ("cooldown")  ← core feature
Like phones: face recognition only when it's a reasonable convenience, password otherwise.

**Rules** (all optional, set in a new "Security" settings group):
| Rule | Default |
|---|---|
| Require password after reboot (first login of the boot) | on |
| Allow face only within **N minutes after the screen locked** | 60 min, "always" option |
| Per place: login screen, lock screen, sudo, admin prompts (polkit), other (su, run0) | all on, login screen off when "after reboot" is on |

Requiring the password at the first login also fixes the keyring problem: that password unlocks GNOME Keyring for the whole session.

**How it works:**
```
auth  [success=ignore default=1]  pam_exec.so quiet /usr/libexec/howdy-gate   ← new, same {include if} as below
auth  sufficient                  pam_howdy.so                                  (gate fails → pam_howdy skipped → password)
```
- **`howdy-gate`** is a small, dependency-free script. It reads `PAM_SERVICE`/`PAM_USER`, the policy in `/etc/howdy-gtk/policy.ini`, and the lock state in `/run/howdy-gtk/<uid>`. It exits 0 to allow a face attempt and 1 to require the password, and it fails closed: on any error the password is used.
- **`howdy-lockwatch`** is a root systemd service with almost no footprint. It subscribes to logind's `LockedHint` changes and session start events, and writes the lock time and the "a password login happened this boot" marker into `/run` (tmpfs). A reboot clears those files, which is exactly what gives "require password after reboot".
  - The marker is set when a session starts that **wasn't** unlocked by face. To detect that, `howdy-gate` records that face was offered and `pam_howdy` succeeded, via a `pam_exec` line in the session phase. This detection is the trickiest part to get right, so it will be verified at the real login screen.
- The service and app get new methods `GetPolicy`/`SetPolicy` (polkit `configure`) and a "Security" group in Settings.
- **Risk:** SELinux may block `pam_exec` from GDM (`xdm_t`). If it does, ship a small policy module next to `howdy-selinux`, and test with enforcing mode on.

## 2. Unlock log with snapshots
Howdy can save photos of failed (and successful) attempts to `/var/log/howdy/snapshots`. This adds a **"Activity" tab**: a timeline of face attempts (time, place, result), with the photo of each failed attempt, so you can see who tried to unlock your machine. It adds toggles for `save_failed`/`save_successful`, a retention period, and "Clear". The service methods `ListSnapshots`/`GetSnapshot`/`ClearSnapshots` require admin, because the photos are sensitive.

## 3. Better enrollment
- A guided multi-capture: "normal light", "with glasses", "dim light", each stored as a labeled model. Recognition quality improves a lot with 2–3 models.
- After enrolling, the app runs `TestRecognition` automatically and offers to add another model if it fails.
- A model's label can be renamed (service method `RenameModel`, which edits the `.dat` JSON).

## 4. Camera & IR
- A dark-frame check in the camera picker: if the IR camera only returns dark frames, the emitter is off. The app explains this and links linux-enable-ir-emitter, and detects whether that tool is installed and configured.
- A `dark_threshold` helper: show the live brightness from the preview next to the threshold.

## 5. Liveness (rubberstamps)
Expose Howdy's "nod" rubberstamp as an "Require a nod" switch (with failsafe), as basic protection against photo attacks. An explainer is included: face unlock is convenience, not strong security.

## 6. Distribution
Translations (`.pot` + gettext in meson), a Copr for Fedora, Debian packaging (`-Dpam_auth_update=true`), Flathub (needs an app ID on a domain you own), and an upstream PR/discussion with boltgolt/howdy about the GTK4 port.

## Not planned
- A GNOME Shell quick-settings toggle: it needs maintenance for every GNOME release. Revisit later.
- A GNOME Settings panel: impossible without patching gnome-control-center.

## Order
1 (policy) → 3 (enrollment) → 2 (activity log) → 4 → 5 → 6. Steps 1 and 2 touch PAM and logs, so each gets a root test session on this machine before it's committed.
