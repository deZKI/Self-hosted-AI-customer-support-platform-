#!/usr/bin/env python3
"""Вспомогательный скрипт генерации ключа шифрования.

Использование:
    python generate_encryption_key.py

Генерирует ключ, подходящий для переменной окружения ENCRYPTION_KEY.
"""

import secrets
import base64


def generate_encryption_key() -> str:
    """Сгенерировать безопасный ключ шифрования"""
    # 32 случайных байта
    key_bytes = secrets.token_bytes(32)
    # В base64 для хранения
    key_b64 = base64.urlsafe_b64encode(key_bytes).decode('utf-8')
    return key_b64


def main():
    print("=" * 60)
    print("Basjoo API Key 加密密钥生成器")
    print("=" * 60)
    print()

    key = generate_encryption_key()

    print("生成的加密密钥:")
    print("-" * 60)
    print(key)
    print("-" * 60)
    print()
    print("使用方法:")
    print("1. 将上述密钥添加到 .env 文件:")
    print(f"   ENCRYPTION_KEY={key}")
    print()
    print("2. 或者在启动服务器时设置环境变量:")
    print(f"   export ENCRYPTION_KEY={key}")
    print()
    print("⚠️  重要安全提示:")
    print("   - 请妥善保管此密钥，丢失后将无法解密已存储的 API Key")
    print("   - 生产环境请使用不同的密钥")
    print("   - 不要将此密钥提交到版本控制")
    print()


if __name__ == "__main__":
    main()
