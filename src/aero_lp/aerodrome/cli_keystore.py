"""
CLI for keystore management.

Commands:
    encrypt   — Encrypt a private key to a keystore file
    info      — Show keystore address (no decryption needed)
    verify    — Test decryption of a keystore file

Usage:
    python -m aero_lp.aerodrome.cli_keystore encrypt
    python -m aero_lp.aerodrome.cli_keystore info
    python -m aero_lp.aerodrome.cli_keystore verify
"""

import argparse
import getpass
import json
import sys

from .keystore import (
    encrypt_key,
    get_default_keystore_path,
    get_keystore_address,
    load_key,
)


def cmd_generate(args: argparse.Namespace) -> None:
    """Generate a brand-new wallet and encrypt to keystore."""
    from eth_account import Account

    acct = Account.create()
    private_key = acct.key.hex()
    address = acct.address

    password = getpass.getpass("Encryption password: ")
    password_confirm = getpass.getpass("Confirm password: ")

    if password != password_confirm:
        print(json.dumps({"success": False, "error": "Passwords do not match"}))
        sys.exit(1)
    if len(password) < 8:
        print(
            json.dumps(
                {"success": False, "error": "Password must be at least 8 characters"}
            )
        )
        sys.exit(1)

    output = args.output or str(get_default_keystore_path())
    try:
        path = encrypt_key("0x" + private_key, password, output)
        result = {
            "success": True,
            "data": {
                "address": address,
                "private_key": "0x" + private_key,
                "keystore_path": str(path),
            },
        }
        print(json.dumps(result, indent=2))
        print(
            "\n⚠️  SAVE THE PRIVATE KEY NOW — it is NOT stored anywhere else.",
            file=sys.stderr,
        )
        print(
            f"⚠️  Fund this address with ETH on Base: {address}",
            file=sys.stderr,
        )
    except Exception as e:
        print(json.dumps({"success": False, "error": str(e)}))
        sys.exit(1)


def cmd_encrypt(args: argparse.Namespace) -> None:
    """Encrypt a private key into a keystore file."""
    # Get private key securely (no echo)
    if args.key:
        private_key = args.key
    else:
        private_key = getpass.getpass("Private key (hex): ")

    if not private_key.strip():
        print(json.dumps({"success": False, "error": "No private key provided"}))
        sys.exit(1)

    # Get password
    password = getpass.getpass("Encryption password: ")
    password_confirm = getpass.getpass("Confirm password: ")

    if password != password_confirm:
        print(json.dumps({"success": False, "error": "Passwords do not match"}))
        sys.exit(1)

    if len(password) < 8:
        print(
            json.dumps(
                {"success": False, "error": "Password must be at least 8 characters"}
            )
        )
        sys.exit(1)

    output = args.output or str(get_default_keystore_path())

    try:
        path = encrypt_key(private_key, password, output)
        address = get_keystore_address(str(path))
        print(
            json.dumps(
                {
                    "success": True,
                    "data": {
                        "address": address,
                        "keystore_path": str(path),
                        "permissions": "600 (owner read/write only)",
                    },
                },
                indent=2,
            )
        )
    except Exception as e:
        print(json.dumps({"success": False, "error": str(e)}))
        sys.exit(1)


def cmd_info(args: argparse.Namespace) -> None:
    """Show keystore address without decrypting."""
    path = args.path or str(get_default_keystore_path())
    try:
        address = get_keystore_address(path)
        print(
            json.dumps(
                {
                    "success": True,
                    "data": {
                        "address": address,
                        "keystore_path": path,
                    },
                },
                indent=2,
            )
        )
    except Exception as e:
        print(json.dumps({"success": False, "error": str(e)}))
        sys.exit(1)


def cmd_verify(args: argparse.Namespace) -> None:
    """Verify keystore decryption works."""
    path = args.path or str(get_default_keystore_path())

    if args.password:
        password = args.password
    else:
        password = getpass.getpass("Keystore password: ")

    try:
        key = load_key(path, password)
        # Show address, never show the key
        from eth_account import Account

        address = Account.from_key(key).address
        print(
            json.dumps(
                {
                    "success": True,
                    "data": {
                        "address": address,
                        "keystore_path": path,
                        "decryption": "OK",
                    },
                },
                indent=2,
            )
        )
    except Exception as e:
        print(json.dumps({"success": False, "error": str(e)}))
        sys.exit(1)


def main() -> None:
    try:
        from dotenv import load_dotenv

        load_dotenv()
    except ImportError:
        pass

    parser = argparse.ArgumentParser(
        prog="cli_keystore",
        description="Manage encrypted keystore files for Base wallet keys",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # generate
    p_gen = sub.add_parser(
        "generate", help="Generate a new wallet and encrypt to keystore"
    )
    p_gen.add_argument(
        "--output", "-o", help="Output path (default: ./base_wallet.json)"
    )

    # encrypt
    p_enc = sub.add_parser("encrypt", help="Encrypt a private key to keystore file")
    p_enc.add_argument("--key", help="Private key (hex). If omitted, prompts securely.")
    p_enc.add_argument(
        "--output",
        "-o",
        help="Output path (default: ./base_wallet.json)",
    )

    # info
    p_info = sub.add_parser("info", help="Show keystore address (no decryption)")
    p_info.add_argument("--path", help="Keystore file path")

    # verify
    p_ver = sub.add_parser("verify", help="Test keystore decryption")
    p_ver.add_argument("--path", help="Keystore file path")
    p_ver.add_argument("--password", help="Password (if omitted, prompts securely)")

    args = parser.parse_args()
    {
        "generate": cmd_generate,
        "encrypt": cmd_encrypt,
        "info": cmd_info,
        "verify": cmd_verify,
    }[args.command](args)


if __name__ == "__main__":
    main()
