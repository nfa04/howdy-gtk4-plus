# howdy-service: root D-Bus service. Native packages only.
prefix = get_option('prefix')
datadir_ = prefix / get_option('datadir')
libexecdir_ = prefix / get_option('libexecdir')
# noarch python code: always <prefix>/lib, independent of lib64
lib_dir = prefix / 'lib' / 'howdy-service'
data_src = '..' / 'data'

install_subdir(
  'howdy_service',
  install_dir: lib_dir,
  exclude_directories: ['__pycache__'],
)

launcher = configure_file(
  input: 'bin/howdy-service.in',
  output: 'howdy-service',
  configuration: {'lib_dir': lib_dir},
)
install_data(launcher, install_dir: libexecdir_, install_mode: 'rwxr-xr-x')

conf = {'LIBEXECDIR': libexecdir_}

dbus_service = configure_file(
  input: data_src / 'org.howdy.FaceUnlock1.service',
  output: 'org.howdy.FaceUnlock1.service',
  configuration: conf,
)
install_data(dbus_service, install_dir: datadir_ / 'dbus-1' / 'system-services')

unit = configure_file(
  input: data_src / 'howdy-service.service',
  output: 'howdy-service.service',
  configuration: conf,
)
systemd = dependency('systemd', required: false)
unitdir = prefix / 'lib' / 'systemd' / 'system'
if systemd.found()
  unitdir = systemd.get_variable(
    pkgconfig: 'systemdsystemunitdir',
    pkgconfig_define: ['prefix', prefix],
    default_value: unitdir,
  )
endif
install_data(unit, install_dir: unitdir)

# --- unlock policy: PAM gate + lock watcher -------------------------------------------------
gate = configure_file(
  input: 'gate/howdy-gate.in',
  output: 'howdy-gate',
  configuration: {'lib_dir': lib_dir},
)
install_data(gate, install_dir: libexecdir_, install_mode: 'rwxr-xr-x')

lockwatch = configure_file(
  input: 'bin/howdy-lockwatch.in',
  output: 'howdy-lockwatch',
  configuration: {'lib_dir': lib_dir},
)
install_data(lockwatch, install_dir: libexecdir_, install_mode: 'rwxr-xr-x')

lockwatch_unit = configure_file(
  input: data_src / 'howdy-lockwatch.service',
  output: 'howdy-lockwatch.service',
  configuration: conf,
)
install_data(lockwatch_unit, install_dir: unitdir)

tmpfilesdir = prefix / 'lib' / 'tmpfiles.d'
install_data(data_src / 'howdy-gtk.tmpfiles.conf', install_dir: tmpfilesdir, rename: 'howdy-gtk.conf')

install_data(data_src / 'org.howdy.FaceUnlock1.conf', install_dir: datadir_ / 'dbus-1' / 'system.d')
install_data(data_src / 'org.howdy.FaceUnlock1.policy', install_dir: datadir_ / 'polkit-1' / 'actions')
install_data(data_src / 'org.howdy.FaceUnlock1.xml', install_dir: datadir_ / 'dbus-1' / 'interfaces')

# pam_backends.py looks here: /usr/share/howdy-service/regen-profile.sh
install_data(
  'data/authselect/regen-profile.sh',
  install_dir: datadir_ / 'howdy-service',
  install_mode: 'rwxr-xr-x',
)

if get_option('pam_auth_update')
  pam_config = configure_file(
    input: 'data/pam-configs/howdy',
    output: 'howdy',
    configuration: conf,
  )
  install_data(pam_config, install_dir: datadir_ / 'pam-configs')
endif
