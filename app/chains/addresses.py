"""Address validation and normalisation for EVM (hex) and TRON (base58check) networks."""

import hashlib

from eth_utils import is_checksum_address, is_hex_address, to_checksum_address

from app.models.enums import ChainFamily

_B58_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_B58_INDEX = {c: i for i, c in enumerate(_B58_ALPHABET)}
TRON_ADDRESS_PREFIX = 0x41


class InvalidAddressError(ValueError):
    pass


def _sha256d(data: bytes) -> bytes:
    return hashlib.sha256(hashlib.sha256(data).digest()).digest()


def b58encode(data: bytes) -> str:
    n = int.from_bytes(data, "big")
    out = ""
    while n:
        n, rem = divmod(n, 58)
        out = _B58_ALPHABET[rem] + out
    pad = len(data) - len(data.lstrip(b"\0"))
    return "1" * pad + out


def b58decode(text: str) -> bytes:
    n = 0
    for ch in text:
        if ch not in _B58_INDEX:
            raise InvalidAddressError("invalid base58 character")
        n = n * 58 + _B58_INDEX[ch]
    body = n.to_bytes((n.bit_length() + 7) // 8, "big") if n else b""
    pad = len(text) - len(text.lstrip("1"))
    return b"\0" * pad + body


def b58check_encode(payload: bytes) -> str:
    return b58encode(payload + _sha256d(payload)[:4])


def b58check_decode(text: str) -> bytes:
    raw = b58decode(text)
    if len(raw) < 5:
        raise InvalidAddressError("too short")
    payload, checksum = raw[:-4], raw[-4:]
    if _sha256d(payload)[:4] != checksum:
        raise InvalidAddressError("bad checksum")
    return payload


def tron_address_from_bytes20(addr20: bytes) -> str:
    if len(addr20) != 20:
        raise InvalidAddressError("TRON address body must be 20 bytes")
    return b58check_encode(bytes([TRON_ADDRESS_PREFIX]) + addr20)


def tron_address_to_bytes20(address: str) -> bytes:
    return b58check_decode(normalize_tron_address(address))[1:]


def normalize_evm_address(address: str) -> str:
    address = address.strip()
    if not is_hex_address(address):
        raise InvalidAddressError("not a 0x-prefixed 20-byte hex address")
    body = address[2:]
    # Mixed case means the sender used an EIP-55 checksum, so it must be correct.
    if body != body.lower() and body != body.upper() and not is_checksum_address(address):
        raise InvalidAddressError("EIP-55 checksum mismatch")
    if int(body, 16) == 0:
        raise InvalidAddressError("zero address is not allowed")
    return to_checksum_address(address)


def normalize_tron_address(address: str) -> str:
    address = address.strip()
    if address.lower().startswith("41") and len(address) == 42:  # hex form 41 + 20 bytes
        try:
            payload = bytes.fromhex(address)
        except ValueError as exc:
            raise InvalidAddressError("invalid hex TRON address") from exc
    else:
        if not (address.startswith("T") and len(address) == 34):
            raise InvalidAddressError("TRON addresses start with T and are 34 characters")
        payload = b58check_decode(address)
    if len(payload) != 21 or payload[0] != TRON_ADDRESS_PREFIX:
        raise InvalidAddressError("not a TRON mainnet-format address")
    if not any(payload[1:]):
        raise InvalidAddressError("zero address is not allowed")
    return b58check_encode(payload)


def normalize_address(family: ChainFamily, address: str) -> str:
    if family == ChainFamily.EVM:
        return normalize_evm_address(address)
    if family == ChainFamily.TRON:
        return normalize_tron_address(address)
    raise InvalidAddressError(f"unsupported chain family {family}")
