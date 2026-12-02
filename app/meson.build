
datadir = get_option('prefix') / get_option('datadir')
appdir = datadir / 'howdy-gtk'
py = import('python').find_installation()

install_data(
    files(
        'src/camera_check_ui.py',
        'src/client.py',
        'src/enroll.py',
        'src/i18n.py',
        'src/init.py',
        'src/liveness_ui.py',
        'src/onboarding.py',
        'src/tab_activity.py',
        'src/tab_models.py',
        'src/tab_settings.py',
        'src/tab_video.py',
        'src/test_dialog.py',
        'src/window.py',
        'src/logo.png',
        'src/logo_about.png',
    ),
    install_dir: appdir,
)

# Launcher
launcher = configure_file(
    input: 'bin/howdy-gtk.in',
    output: 'howdy-gtk',
    configuration: {
        'python_path': py.full_path(),
        'script_path': appdir / 'init.py',
    },
)
install_data(launcher, install_dir: get_option('prefix') / get_option('bindir'), install_mode: 'rwxr-xr-x')

# Desktop entry, AppStream metadata and icon
desktop = configure_file(
    input: 'data/org.howdy.HowdyGtk.desktop.in',
    output: 'org.howdy.HowdyGtk.desktop',
    copy: true,
)
install_data(desktop, install_dir: datadir / 'applications')

metainfo = configure_file(
    input: 'data/org.howdy.HowdyGtk.metainfo.xml.in',
    output: 'org.howdy.HowdyGtk.metainfo.xml',
    copy: true,
)
install_data(metainfo, install_dir: datadir / 'metainfo')

install_data(
    'data/icons/hicolor/256x256/apps/org.howdy.HowdyGtk.png',
    install_dir: datadir / 'icons' / 'hicolor' / '256x256' / 'apps',
)
