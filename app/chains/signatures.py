"""Recover the signer of a wallet-ownership message.

EVM:  EIP-191 personal_sign ("\\x19Ethereum Signed Message:\\n" + byte length + message), as
      produced by MetaMask, WalletConnect and Trust Wallet.
TRON: TronWeb signMessageV2 ("\\x19TRON Signed Message:\\n" + byte length + message), as produced
      by TronLink and WalletConnect-TRON. The legacy v1 trx.sign(hexString) format is not accepted.
"""

from eth_account import Account
from eth_account.messages import encode_defunct
from eth_keys import keys
from eth_utils import keccak

from app.chains.addresses import normalize_evm_address, tron_address_from_bytes20
from app.models.enums import ChainFamily

TRON_MESSAGE_PREFIX = b"\x19TRON Signed Message:\n"


class InvalidSignatureError(ValueError):
    pass


def _signature_bytes(signature: str) -> bytes:
    sig = signature.strip()
    sig = sig[2:] if sig.lower().startswith("0x") else sig
    try:
        raw = bytes.fromhex(sig)
    except ValueError as exc:
        raise InvalidSignatureError("signature must be hex") from exc
    if len(raw) != 65:
        raise InvalidSignatureError("signature must be 65 bytes (r, s, v)")
    return raw


def tron_message_hash(message: str) -> bytes:
    data = message.encode()
    return keccak(TRON_MESSAGE_PREFIX + str(len(data)).encode() + data)


def recover_evm_signer(message: str, signature: str) -> str:
    raw = _signature_bytes(signature)
    try:
        return normalize_evm_address(
            Account.recover_message(encode_defunct(text=message), signature=raw)
        )
    except Exception as exc:  # malformed r/s/v
        raise InvalidSignatureError("could not recover signer") from exc


def recover_tron_signer(message: str, signature: str) -> str:
    raw = bytearray(_signature_bytes(signature))
    v = raw[64]
    if v >= 27:
        v -= 27
    if v not in (0, 1):
        raise InvalidSignatureError("invalid recovery id")
    raw[64] = v
    try:
        public_key = keys.Signature(bytes(raw)).recover_public_key_from_msg_hash(
            tron_message_hash(message)
        )
    except Exception as exc:
        raise InvalidSignatureError("could not recover signer") from exc
    return tron_address_from_bytes20(keccak(public_key.to_bytes())[-20:])


def recover_signer(family: ChainFamily, message: str, signature: str) -> str:
    if family == ChainFamily.EVM:
        return recover_evm_signer(message, signature)
    if family == ChainFamily.TRON:
        return recover_tron_signer(message, signature)
    raise InvalidSignatureError(f"unsupported chain family {family}")
