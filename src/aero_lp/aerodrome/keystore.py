"""
Encrypted Keystore for Private Keys

Uses Ethereum-standard keystore format (scrypt + AES-128-CTR) via eth_account.
Private keys are encrypted at rest — only the password is needed at runtime.

Usage:
    # One-time: encrypt key to file
    from aero_lp.aerodrome.keystore import encrypt_key, load_key

    encrypt_key("0xabc...", "strong-password", "keystore.json")

    # At runtime: decrypt
    key = load_key("keystore.json", password="strong-password")
    # or with env var:
    key = load_key("keystore.json")  # reads KEYSTORE_PASSWORD env var
"""

import json
import logging
import os
from pathlib import Path
from typing import Optional

from eth_account import Account

logger = logging.getLogger(__name__)

DEFAULT_KEYSTORE_FILE = "base_wallet.json"
ENV_KEYSTORE_PASSWORD = "KEYSTORE_PASSWORD"
ENV_KEYSTORE_PATH = "KEYSTORE_PATH"


def get_default_wallet_address() -> Optional[str]:
    """Read wallet address from keystore file without decryption.

    Returns checksummed address or None if keystore not found.
    """
    try:
        path = get_default_keystore_path()
        if not path.exists():
            return None
        data = json.loads(path.read_text())
        addr = data.get("address", "")
        if not addr:
            return None
        from eth_utils import to_checksum_address
        return to_checksum_address("0x" + addr)
    except Exception:
        return None


def get_default_keystore_path() -> Path:
    """Return the default keystore path.

    Resolution order:
    1. ``KEYSTORE_PATH`` env var
    2. ``./base_wallet.json`` in the current working directory
    """
    env_path = os.environ.get(ENV_KEYSTORE_PATH)
    if env_path:
        return Path(env_path)

    return Path.cwd() / DEFAULT_KEYSTORE_FILE


def encrypt_key(
    private_key: str,
    password: str,
    output_path: Optional[str] = None,
) -> Path:
    """Encrypt a private key to an Ethereum keystore file.

    Args:
        private_key: Hex-encoded private key (with or without 0x prefix).
        password: Encryption password.
        output_path: Where to save. Defaults to ``./base_wallet.json``.

    Returns:
        Path to the created keystore file.
    """
    path = Path(output_path) if output_path else get_default_keystore_path()
    path.parent.mkdir(parents=True, exist_ok=True)

    # Validate key by deriving address
    account = Account.from_key(private_key)
    keystore = Account.encrypt(private_key, password)

    with open(path, "w") as f:
        json.dump(keystore, f, indent=2)

    # Restrict permissions (owner read/write only)
    os.chmod(path, 0o600)

    logger.info("Keystore created for %s at %s", account.address, path)
    return path


def load_key(
    keystore_path: Optional[str] = None,
    password: Optional[str] = None,
) -> str:
    """Decrypt a private key from an Ethereum keystore file.

    Args:
        keystore_path: Path to keystore file. Defaults to KEYSTORE_PATH env var
                       or ``./base_wallet.json``.
        password: Decryption password. Falls back to KEYSTORE_PASSWORD env var.

    Returns:
        Hex-encoded private key (with 0x prefix).

    Raises:
        FileNotFoundError: Keystore file doesn't exist.
        ValueError: Wrong password or corrupt keystore.
    """
    path = Path(keystore_path) if keystore_path else get_default_keystore_path()

    if not path.exists():
        raise FileNotFoundError(f"Keystore not found: {path}")

    pwd = password or os.environ.get(ENV_KEYSTORE_PASSWORD)
    if not pwd:
        raise ValueError(
            f"No password provided. Pass password= or set {ENV_KEYSTORE_PASSWORD} env var."
        )

    with open(path) as f:
        keystore = json.load(f)

    try:
        key_bytes = Account.decrypt(keystore, pwd)
    except Exception as e:
        raise ValueError(f"Failed to decrypt keystore: {e}") from e

    return "0x" + key_bytes.hex()


def get_keystore_address(keystore_path: Optional[str] = None) -> str:
    """Read the wallet address from a keystore file without decrypting.

    Args:
        keystore_path: Path to keystore file. Uses default if not provided.

    Returns:
        Checksummed wallet address.
    """
    path = Path(keystore_path) if keystore_path else get_default_keystore_path()

    if not path.exists():
        raise FileNotFoundError(f"Keystore not found: {path}")

    with open(path) as f:
        keystore = json.load(f)

    from web3 import Web3
    return Web3.to_checksum_address("0x" + keystore["address"])
