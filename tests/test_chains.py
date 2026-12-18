import pytest
from eth_account import Account
from eth_account.messages import encode_defunct
from eth_keys import keys
from eth_utils import keccak

from app.chains.addresses import (
    InvalidAddressError,
    normalize_evm_address,
    normalize_tron_address,
    tron_address_from_bytes20,
    tron_address_to_bytes20,
)
from app.chains.signatures import (
    InvalidSignatureError,
    recover_evm_signer,
    recover_tron_signer,
    tron_message_hash,
)

USDT_TRC20 = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"
USDT_ERC20 = "0xdAC17F958D2ee523a2206206994597C13D831ec7"


def tron_sign(private_key: bytes, message: str) -> tuple[str, str]:
    pk = keys.PrivateKey(private_key)
    address = tron_address_from_bytes20(keccak(pk.public_key.to_bytes())[-20:])
    sig = bytearray(pk.sign_msg_hash(tron_message_hash(message)).to_bytes())
    sig[64] += 27  # wallets return v as 27/28
    return address, "0x" + sig.hex()


class TestEvmAddresses:
    def test_lowercase_is_checksummed(self):
        assert normalize_evm_address(USDT_ERC20.lower()) == USDT_ERC20

    def test_valid_checksum_kept(self):
        assert normalize_evm_address(USDT_ERC20) == USDT_ERC20

    @pytest.mark.parametrize(
        "bad",
        [
            "0xdAC17F958D2ee523a2206206994597C13D831Ec7",  # one letter's case flipped
            "dAC17F958D2ee523a2206206994597C13D831ec7",  # no 0x
            "0x1234",
            "0x" + "0" * 40,  # zero address
            "0xZZC17F958D2ee523a2206206994597C13D831ec7",
        ],
    )
    def test_rejects(self, bad):
        with pytest.raises(InvalidAddressError):
            normalize_evm_address(bad)


class TestTronAddresses:
    def test_known_address_round_trip(self):
        assert normalize_tron_address(USDT_TRC20) == USDT_TRC20

    def test_hex_form_accepted(self):
        hex_form = "41" + tron_address_to_bytes20(USDT_TRC20).hex()
        assert normalize_tron_address(hex_form) == USDT_TRC20

    @pytest.mark.parametrize(
        "bad",
        [
            "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6u",  # checksum broken
            "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6",  # too short
            "XR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t",
            USDT_ERC20,
            "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj0t",  # '0' is not base58
        ],
    )
    def test_rejects(self, bad):
        with pytest.raises(InvalidAddressError):
            normalize_tron_address(bad)


class TestSignatures:
    def test_evm_round_trip(self):
        acct = Account.create()
        msg = "line one\nline two"
        sig = Account.sign_message(encode_defunct(text=msg), acct.key).signature.hex()
        assert recover_evm_signer(msg, sig) == acct.address

    def test_evm_other_message_recovers_other_address(self):
        acct = Account.create()
        sig = Account.sign_message(encode_defunct(text="a"), acct.key).signature.hex()
        assert recover_evm_signer("b", sig) != acct.address

    def test_tron_round_trip(self):
        acct = Account.create()
        address, sig = tron_sign(acct.key, "prove ownership")
        assert recover_tron_signer("prove ownership", sig) == address

    def test_tron_signature_is_not_an_evm_signature(self):
        # The two prefixes differ, so a signature can't be replayed across chain families.
        acct = Account.create()
        _, sig = tron_sign(acct.key, "msg")
        assert recover_evm_signer("msg", sig) != acct.address

    @pytest.mark.parametrize("bad", ["0x1234", "zz" * 65, "00" * 64])
    def test_malformed(self, bad):
        with pytest.raises(InvalidSignatureError):
            recover_tron_signer("m", bad)


class TestRealWalletLibraryVectors:
    """Signatures produced by the real client libraries (TronWeb 6.5.1 signMessageV2 and
    ethers 6.17 signMessage) for a throwaway key. Guards compatibility with real wallets."""

    MSG = "wallet.test wants you to prove you own this wallet address.\n\nNonce: abc123"

    def test_tronweb_sign_message_v2(self):
        sig = (
            "0x9f5aed4f152864025a9ac34dce77232d65beff73bc84457693a9c28a7c564ee0575ea08e83665f1793a9"
            "3f43c227061b54fad224728df8622b3dfb5ee68991171c"
        )
        assert recover_tron_signer(self.MSG, sig) == "TE2H9hWjzYdwzDFRJfx9BFhr4MmjH1CHaz"

    def test_ethers_sign_message(self):
        sig = (
            "0xa8f830dbb866074c93be8df58647f5596471f4109f7a1fab8167bdaaeed8c35f52f2c135cc120e3cf68b"
            "ce349cbe22761b355b45159b2df22b3e428872d152441b"
        )
        assert recover_evm_signer(self.MSG, sig) == "0x2c7536E3605D9C16a7a3D7b1898e529396a65c23"
