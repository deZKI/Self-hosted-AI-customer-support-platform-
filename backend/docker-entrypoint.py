#!/usr/bin/env python3
"""
Docker entrypoint script that ensures proper permissions and switches to non-root user.
"""

import os
import pwd
import secrets
import stat
import subprocess
import sys
from pathlib import Path

if "/app" not in sys.path:
    sys.path.insert(0, "/app")

INSECURE_SECRET_VALUES = {
    "",
    "change-me-in-production",
    "your-secret-key-change-in-production",
    "dev-secret-key",
}
DEFAULT_SECRET_KEY_FILE = "/app/data/.secret_key"
DEFAULT_ENCRYPTION_KEY_FILE = "/app/data/.encryption_key"
DEFAULT_ALLOWED_METHODS = "GET,POST,PUT,DELETE,OPTIONS"
DEFAULT_ALLOWED_HEADERS = "Content-Type,Authorization,X-Requested-With,Accept"


def _is_missing_or_insecure_secret(value: str) -> bool:
    normalized = (value or "").strip()
    return not normalized or normalized in INSECURE_SECRET_VALUES


def ensure_data_directory():
    """Ensure data directory exists with correct permissions."""
    data_dir = "/app/data"

    if not os.path.exists(data_dir):
        print(f"Создание каталога данных: {data_dir}")
        os.makedirs(data_dir, exist_ok=True)

    try:
        user_info = pwd.getpwnam("basjoo")
        uid = user_info.pw_uid
        gid = user_info.pw_gid

        print(f"Исправление прав для {data_dir}")
        os.chown(data_dir, uid, gid)
        os.chmod(data_dir, 0o755)

        for root, dirs, files in os.walk(data_dir):
            os.chown(root, uid, gid)
            os.chmod(root, 0o755)

            for dirname in dirs:
                path = os.path.join(root, dirname)
                os.chown(path, uid, gid)
                os.chmod(path, 0o755)

            for filename in files:
                path = os.path.join(root, filename)
                os.chown(path, uid, gid)
    except KeyError:
        print("Предупреждение: пользователь basjoo не найден, запуск от текущего пользователя")
        return None, None

    return uid, gid


def apply_lenient_defaults():
    """Apply permissive defaults so first-run deployments succeed without a populated .env."""
    secret_key_file = (
        os.environ.get("SECRET_KEY_FILE", "").strip() or DEFAULT_SECRET_KEY_FILE
    )
    encryption_key_file = (
        os.environ.get("ENCRYPTION_KEY_FILE", "").strip() or DEFAULT_ENCRYPTION_KEY_FILE
    )
    os.environ["SECRET_KEY_FILE"] = secret_key_file
    os.environ["ENCRYPTION_KEY_FILE"] = encryption_key_file

    if not os.environ.get("ALLOWED_ORIGINS", "").strip():
        os.environ["ALLOWED_ORIGINS"] = "*"
        print("ALLOWED_ORIGINS не задан; по умолчанию '*' для zero-config развёртывания")

    if not os.environ.get("ALLOWED_METHODS", "").strip():
        os.environ["ALLOWED_METHODS"] = DEFAULT_ALLOWED_METHODS

    if not os.environ.get("ALLOWED_HEADERS", "").strip():
        os.environ["ALLOWED_HEADERS"] = DEFAULT_ALLOWED_HEADERS


def _load_secret_from_file(secret_key_file: str):
    try:
        path = Path(secret_key_file)
        if not path.exists():
            return None

        secret_key = path.read_text(encoding="utf-8").strip()
        return secret_key or None
    except Exception as exc:
        print(f"Предупреждение: не удалось прочитать SECRET_KEY из {secret_key_file}: {exc}")
        return None


def _generate_and_save_secret(secret_key_file: str) -> str:
    secret_key = secrets.token_urlsafe(32)
    path = Path(secret_key_file)

    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(secret_key, encoding="utf-8")
        path.chmod(stat.S_IRUSR | stat.S_IWUSR)
        print(f"Создан постоянный файл SECRET_KEY: {secret_key_file}")
    except Exception as exc:
        print(
            f"Предупреждение: не удалось сохранить SECRET_KEY в {secret_key_file}: {exc}. "
            "Используется in-memory fallback-секрет для этого контейнера."
        )

    return secret_key


def ensure_secret_key():
    """Ensure SECRET_KEY is always available, preferring a persistent file fallback."""
    secret_key_file = os.environ.get("SECRET_KEY_FILE", DEFAULT_SECRET_KEY_FILE)
    secret_key = os.environ.get("SECRET_KEY", "")

    if not _is_missing_or_insecure_secret(secret_key):
        print("Используется SECRET_KEY из окружения")
        return secret_key

    file_secret = _load_secret_from_file(secret_key_file)
    if file_secret:
        os.environ["SECRET_KEY"] = file_secret
        print(f"SECRET_KEY загружен из {secret_key_file}")
        return file_secret

    generated_secret = _generate_and_save_secret(secret_key_file)
    os.environ["SECRET_KEY"] = generated_secret
    print("SECRET_KEY не настроен; автоматически сгенерирован fallback-секрет")
    return generated_secret


def check_encryption_key():
    """Check encryption key file status."""
    key_file = os.environ.get("ENCRYPTION_KEY_FILE", DEFAULT_ENCRYPTION_KEY_FILE)

    if os.path.exists(key_file):
        print(f"Файл ключа шифрования существует: {key_file}")
        stat_info = os.stat(key_file)
        print(f"  Права: {oct(stat_info.st_mode)[-3:]}")
        print(f"  Владелец: {stat_info.st_uid}")
    else:
        print(f"Файл ключа шифрования будет создан автоматически: {key_file}")


def validate_secret_key():
    """Ensure SECRET_KEY is resolved even when production validation is enabled."""
    require_secret_key = os.environ.get("REQUIRE_SECRET_KEY", "").lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    secret_key = os.environ.get("SECRET_KEY", "")

    if _is_missing_or_insecure_secret(secret_key):
        print("Ошибка: SECRET_KEY не удалось определить при запуске")
        sys.exit(1)

    if require_secret_key:
        print("REQUIRE_SECRET_KEY включён и валидный SECRET_KEY доступен")


def drop_privileges(uid, gid):
    """Drop privileges to specified user."""
    if uid is None or gid is None:
        return

    os.setgid(gid)
    os.setuid(uid)

    home_dir = "/app"
    os.environ["HOME"] = home_dir
    os.chdir(home_dir)

    new_uid = os.getuid()
    new_gid = os.getgid()
    print(f"Привилегии понижены до UID={new_uid}, GID={new_gid}, HOME={home_dir}")


def main():
    """Main entrypoint function."""
    if os.getuid() == 0:
        uid, gid = ensure_data_directory()

        if uid is not None:
            print("Переключение на пользователя basjoo...")
            drop_privileges(uid, gid)
    else:
        print(f"Запуск от UID={os.getuid()}, понижение привилегий пропущено")

    apply_lenient_defaults()
    ensure_secret_key()
    validate_secret_key()
    check_encryption_key()

    cmd = sys.argv[1:]
    if not cmd:
        cmd = ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]

    print(f"Запуск приложения: {' '.join(cmd)}")
    sys.exit(subprocess.call(cmd))


if __name__ == "__main__":
    main()
