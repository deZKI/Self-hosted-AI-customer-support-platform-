"""Шифрование чувствительных данных (например API keys).

Источники ключа:
1. Переменная окружения ENCRYPTION_KEY
2. Автосгенерированный ключ в файле (предпочтительно в проде)
"""
import os
import base64
import hashlib
import logging

from app.core.logging import safe_error_message
import stat
from functools import lru_cache
from pathlib import Path
from typing import Optional
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

logger = logging.getLogger(__name__)

# Префикс-маркер зашифрованных значений
ENCRYPTION_MARKER = "enc:"

# Путь по умолчанию для автосгенерированного ключа
DEFAULT_KEY_FILE = "/app/data/.encryption_key"


def _get_key_file_path() -> str:
    """Путь к файлу ключа шифрования.

    Берёт ENCRYPTION_KEY_FILE, иначе путь по умолчанию.
    """
    return os.environ.get("ENCRYPTION_KEY_FILE", DEFAULT_KEY_FILE)


def _generate_and_save_key(key_file: str) -> str:
    """Сгенерировать ключ шифрования и сохранить в файл.

    Args:
        key_file: путь к файлу ключа.

    Returns:
        Сгенерированный ключ.
    """
    key = Fernet.generate_key().decode()

    key_path = Path(key_file)
    key_path.parent.mkdir(parents=True, exist_ok=True)

    # Права 600: читать/писать может только владелец файла
    with open(key_file, 'w') as f:
        f.write(key)

    os.chmod(key_file, stat.S_IRUSR | stat.S_IWUSR)

    logger.info("Сгенерирован новый ключ шифрования и сохранён в %s", key_file)
    return key


# Стабильная per-installation соль из источника ключа.
# Без фиксированной соли и без потери читаемости ciphertext после рестарта.
_per_install_salt: Optional[bytes] = None


def _get_per_install_salt() -> bytes:
    global _per_install_salt
    if _per_install_salt is not None:
        return _per_install_salt

    key = _get_or_create_encryption_key() or ""
    if key:
        _per_install_salt = hashlib.sha256(key.encode()).digest()[:16]
        return _per_install_salt

    # Fallback для plaintext-режима; шифрование всё равно недоступно.
    _per_install_salt = b"basjoo_plaintext!"
    return _per_install_salt


def _load_key_from_file(key_file: str) -> Optional[str]:
    """Загрузить ключ шифрования из файла.

    Args:
        key_file: путь к файлу ключа.

    Returns:
        Ключ, если файл есть и читается; иначе None.
    """
    try:
        if os.path.exists(key_file):
            with open(key_file, 'r') as f:
                key = f.read().strip()
            logger.debug("Ключ шифрования загружен из %s", key_file)
            return key
    except Exception as e:
        logger.warning("Не удалось загрузить ключ шифрования из %s: %s", key_file, safe_error_message(e))

    return None


@lru_cache(maxsize=1)
def _get_or_create_encryption_key() -> Optional[str]:
    """Ключ шифрования: env → файл → автогенерация.

    Результат кэшируется, чтобы не читать файл повторно.

    Приоритет:
    1. ENCRYPTION_KEY
    2. Существующий файл ключа
    3. Новый файл (если каталог доступен для записи)

    Returns:
        Ключ шифрования или None, если шифрование включить нельзя.
    """
    # 1. Переменная окружения
    env_key = os.environ.get("ENCRYPTION_KEY")
    if env_key:
        logger.debug("Используется ключ шифрования из переменной ENCRYPTION_KEY")
        return env_key

    # 2. Файл
    key_file = _get_key_file_path()
    file_key = _load_key_from_file(key_file)
    if file_key:
        return file_key

    # 3. Автогенерация
    try:
        return _generate_and_save_key(key_file)
    except Exception as e:
        logger.warning(
            "Не удалось создать файл ключа шифрования %s: %s. "
            "API-ключи будут храниться в открытом виде. "
            "Задайте ENCRYPTION_KEY или сделайте каталог ключа доступным для записи.",
            key_file,
            safe_error_message(e),
        )
        return None


class ApiKeyEncryption:
    """Шифрование и расшифровка API keys."""

    def __init__(self, encryption_key: Optional[str] = None):
        """
        Инициализация шифрования.

        Args:
            encryption_key: ключ Fernet (base64) или пароль.
                           Если не задан — автоопределение/генерация.
        """
        key = encryption_key or _get_or_create_encryption_key()

        if not key:
            # Без ключа — хранение plaintext
            self._fernet: Optional[Fernet] = None
            return

        # Уже готовый Fernet-ключ (44 символа base64 от 32 байт)
        if len(key) == 44:
            try:
                base64.urlsafe_b64decode(key)
                self._fernet = Fernet(key.encode())
                return
            except Exception:
                pass

        # Иначе — PBKDF2 от пароля с per-installation солью
        kdf = PBKDF2HMAC(
            algorithm=hashes.SHA256(),
            length=32,
            salt=_get_per_install_salt(),
            iterations=100000,
        )
        derived_key = base64.urlsafe_b64encode(kdf.derive(key.encode()))
        self._fernet = Fernet(derived_key)

    def encrypt(self, plaintext: Optional[str]) -> Optional[str]:
        """
        Зашифровать строку.

        Args:
            plaintext: исходная строка.

        Returns:
            Ciphertext с префикс-маркером или оригинал, если шифрования нет.
        """
        if not plaintext:
            return plaintext

        if plaintext.startswith(ENCRYPTION_MARKER):
            return plaintext

        if self._fernet is None:
            # Предупреждаем оператора: ключи уйдут в БД открытым текстом.
            logger.warning(
                "API-ключ сохраняется в открытом виде: шифрование не настроено. "
                "Задайте ENCRYPTION_KEY или убедитесь, что файл ключа существует."
            )
            return plaintext

        try:
            encrypted = self._fernet.encrypt(plaintext.encode())
            return f"{ENCRYPTION_MARKER}{encrypted.decode()}"
        except Exception as e:
            logger.error("Шифрование не удалось: %s", safe_error_message(e))
            # Лучше plaintext, чем потерять данные
            return plaintext

    def decrypt(self, ciphertext: Optional[str]) -> Optional[str]:
        """
        Расшифровать строку.

        Args:
            ciphertext: строка (с маркером или без).

        Returns:
            Plaintext; оригинал, если не зашифровано; None при сбое расшифровки.
        """
        if not ciphertext:
            return ciphertext

        if not ciphertext.startswith(ENCRYPTION_MARKER):
            return ciphertext

        if self._fernet is None:
            logger.warning(
                "Невозможно расшифровать API-ключ — ключ шифрования недоступен. "
                "Задайте ENCRYPTION_KEY или убедитесь, что файл ключа существует."
            )
            # Без маркера — вызывающий видит, что значение всё ещё ciphertext
            return ciphertext[len(ENCRYPTION_MARKER):]

        try:
            encrypted_data = ciphertext[len(ENCRYPTION_MARKER):].encode()
            decrypted = self._fernet.decrypt(encrypted_data)
            return decrypted.decode()
        except Exception as e:
            logger.error("Расшифровка не удалась: %s", safe_error_message(e))
            return None

    def is_encrypted(self, value: Optional[str]) -> bool:
        """Проверить, зашифровано ли значение."""
        return bool(value and value.startswith(ENCRYPTION_MARKER))


# Глобальный экземпляр
_encryption_instance: Optional[ApiKeyEncryption] = None


def get_encryption() -> ApiKeyEncryption:
    """Глобальный экземпляр шифрования."""
    global _encryption_instance
    if _encryption_instance is None:
        _encryption_instance = ApiKeyEncryption()
    return _encryption_instance


def encrypt_api_key(plaintext: Optional[str]) -> Optional[str]:
    """Зашифровать API key."""
    return get_encryption().encrypt(plaintext)


def decrypt_api_key(ciphertext: Optional[str]) -> Optional[str]:
    """Расшифровать API key."""
    return get_encryption().decrypt(ciphertext)


def is_api_key_encrypted(value: Optional[str]) -> bool:
    """Проверить, зашифрован ли API key."""
    return get_encryption().is_encrypted(value)


def generate_encryption_key() -> str:
    """Сгенерировать новый ключ шифрования."""
    return Fernet.generate_key().decode()
