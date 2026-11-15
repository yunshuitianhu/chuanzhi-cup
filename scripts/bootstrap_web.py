"""Install the locked dependencies in a local environment, then launch the Web app."""
from hashlib import sha256
from pathlib import Path
import subprocess
import sys
import venv

from serve_web import check_frontend


def main() -> int:
    if sys.version_info < (3, 11):
        print('[ERROR] 请安装 Python 3.11 或更新版本后重试。', file=sys.stderr)
        return 1
    root = Path(__file__).resolve().parents[1]
    requirements = root / 'requirements-lock.txt'
    environment = root / '.venv-web'
    python = environment / 'Scripts' / 'python.exe'
    marker = environment / '.installed-lock'
    try:
        check_frontend(root / 'frontend' / 'dist')
        fingerprint = sha256(requirements.read_bytes() + f'{root}\n{sys.executable}\n{sys.version}'.encode()).hexdigest()
        if not python.is_file() or not marker.is_file() or marker.read_text(encoding='ascii') != fingerprint:
            print('[INFO] 正在准备独立运行环境并安装依赖。首次启动需要联网，请保持此窗口开启。', flush=True)
            marker.unlink(missing_ok=True)
            venv.EnvBuilder(with_pip=True).create(environment)
            subprocess.run([str(python), '-m', 'pip', 'install', '--disable-pip-version-check', '-r', str(requirements)],
                           cwd=root, check=True)
            marker.write_text(fingerprint, encoding='ascii')
    except (OSError, RuntimeError, subprocess.CalledProcessError) as exc:
        print(f'[ERROR] 启动准备失败：{exc}', file=sys.stderr)
        return 1
    try:
        return subprocess.call([str(python), str(root / 'scripts' / 'serve_web.py'),
                                '--auto-port', '--open-browser', *sys.argv[1:]], cwd=root)
    except KeyboardInterrupt:
        return 0


if __name__ == '__main__':
    raise SystemExit(main())
