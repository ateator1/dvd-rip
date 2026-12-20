#!/usr/bin/env python3
"""Install Disc Studio into this user's GNOME application menu."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QImage

ROOT = Path(__file__).resolve().parent
APP_ID = 'disc-studio'


def atomic_write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.disc-studio-', delete=False) as stream:
        temporary = Path(stream.name)
        stream.write(data)
    try:
        temporary.chmod(0o644)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data-dir', type=Path, help='Alternate XDG data directory for a test installation')
    args = parser.parse_args()
    data_dir = args.data_dir or Path(os.environ.get('XDG_DATA_HOME') or Path.home() / '.local/share')
    data_dir = data_dir.expanduser().resolve()
    source = ROOT / 'assets/disc-studio.png'
    image = QImage(str(source))
    if image.isNull():
        parser.error(f'Generated icon is missing or invalid: {source}')
    launcher = ROOT / 'launch-gui.sh'
    if not launcher.is_file() or not os.access(launcher, os.X_OK):
        parser.error(f'GUI launcher is missing or not executable: {launcher}')
    icon_root = data_dir / 'icons/hicolor'
    for size in (32, 48, 64, 128, 256, 512):
        destination = icon_root / f'{size}x{size}/apps/{APP_ID}.png'
        destination.parent.mkdir(parents=True, exist_ok=True)
        # Icon-theme packaging sizes only; preserve the generated artwork/alpha.
        scaled = image.scaled(size, size, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        with tempfile.NamedTemporaryFile(dir=destination.parent, prefix='.disc-studio-', suffix='.png', delete=False) as tmp:
            temp_icon = Path(tmp.name)
        try:
            if not scaled.save(str(temp_icon), 'PNG'):
                raise OSError(f'Cannot write icon: {destination}')
            temp_icon.chmod(0o644)
            os.replace(temp_icon, destination)
        finally:
            temp_icon.unlink(missing_ok=True)
    # Desktop-file Exec uses its own quoting rules, never a shell.
    executable = str(launcher).replace('\\', '\\\\').replace('"', '\\"').replace('`', '\\`').replace('$', '\\$')
    desktop = '\n'.join([
        '[Desktop Entry]', 'Version=1.0', 'Type=Application', 'Name=Disc Studio',
        'GenericName=DVD Movie Ripper',
        'Comment=Create one movie with the audio language you choose',
        f'Exec="{executable}"', f'Path={ROOT}', f'Icon={APP_ID}',
        'Terminal=false', 'Categories=AudioVideo;Video;',
        'Keywords=DVD;Movie;Rip;Audio;English;Disc;',
        'StartupNotify=true', f'StartupWMClass={APP_ID}', '',
    ])
    desktop_path = data_dir / f'applications/{APP_ID}.desktop'
    # Validate before replacing the installed desktop entry.
    validator = shutil.which('desktop-file-validate')
    if validator:
        with tempfile.TemporaryDirectory(prefix='disc-studio-desktop-') as work:
            candidate = Path(work) / f'{APP_ID}.desktop'
            candidate.write_text(desktop, encoding='utf-8')
            subprocess.run([validator, str(candidate)], check=True)
    atomic_write(desktop_path, desktop.encode('utf-8'))
    for command in (
        ['update-desktop-database', str(desktop_path.parent)],
        ['gtk-update-icon-cache', '-f', '-t', str(icon_root)],
    ):
        if shutil.which(command[0]):
            result = subprocess.run(command, capture_output=True, text=True, check=False)
            if result.returncode:
                print(f'NOTE: {command[0]}: {result.stderr.strip()}')
    print('INSTALLED: Disc Studio')
    print(f'Launcher: {desktop_path}')
    print(f'Icons: {icon_root}/<size>x<size>/apps/{APP_ID}.png')
    print('Open the application launcher and search for Disc Studio.')


if __name__ == '__main__':
    main()
