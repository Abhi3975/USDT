"""The few ABI pieces the token adapters need. Selectors are keccak256 of the signature."""

from eth_abi import decode
from eth_utils import keccak

SEL_BALANCE_OF = "0x70a08231"  # balanceOf(address)
SEL_DECIMALS = "0x313ce567"  # decimals()
SEL_SYMBOL = "0x95d89b41"  # symbol()
SEL_NAME = "0x06fdde03"  # name()


class AbiDecodeError(ValueError):
    pass


def encode_address_arg(addr20: bytes) -> str:
    """One address argument, left-padded to 32 bytes, as hex without 0x."""
    if len(addr20) != 20:
        raise ValueError("address must be 20 bytes")
    return addr20.rjust(32, b"\0").hex()


def decode_uint256(hex_data: str) -> int:
    data = hex_data[2:] if hex_data.startswith("0x") else hex_data
    if len(data) < 64:
        raise AbiDecodeError(f"expected 32 bytes, got {len(data) // 2}")
    return int(data[:64], 16)


def decode_string(hex_data: str) -> str:
    """ABI string, or bytes32 for old tokens that return their symbol that way."""
    raw = bytes.fromhex(hex_data[2:] if hex_data.startswith("0x") else hex_data)
    if len(raw) == 32:
        return raw.rstrip(b"\0").decode("utf-8", "replace")
    try:
        return decode(["string"], raw)[0]
    except Exception as exc:
        raise AbiDecodeError("not an ABI string") from exc


def format_units(raw: int, decimals: int, min_fraction: int = 2) -> str:
    """Integer base units to a decimal string, without floating point.

    format_units(250_000_000, 6) == "250.00"; format_units(1_234_567, 6) == "1.234567"
    """
    if raw < 0:
        raise ValueError("negative amount")
    if decimals == 0:
        return str(raw)
    whole, frac = divmod(raw, 10**decimals)
    frac_s = str(frac).rjust(decimals, "0").rstrip("0")
    frac_s = frac_s.ljust(min(min_fraction, decimals), "0")
    return f"{whole}.{frac_s}" if frac_s else str(whole)


SEL_TRANSFER = "0xa9059cbb"  # transfer(address,uint256)
TRANSFER_TOPIC = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"


def encode_transfer(to20: bytes, amount: int) -> str:
    """Calldata for transfer(to, amount), hex without 0x."""
    if not 0 < amount < 2**256:
        raise ValueError("amount out of range")
    return SEL_TRANSFER[2:] + encode_address_arg(to20) + format(amount, "064x")


def topic_to_address20(topic: str) -> bytes:
    t = topic[2:] if topic.startswith("0x") else topic
    if len(t) != 64 or int(t[:24] or "0", 16) != 0:
        raise AbiDecodeError("topic is not an address")
    return bytes.fromhex(t[24:])


assert keccak(text="balanceOf(address)")[:4].hex() == SEL_BALANCE_OF[2:]
assert keccak(text="transfer(address,uint256)")[:4].hex() == SEL_TRANSFER[2:]
assert "0x" + keccak(text="Transfer(address,address,uint256)").hex() == TRANSFER_TOPIC
