import unittest
from unittest.mock import Mock

import base58

from solana.diagnostics import full_public_id
from ui.components.walletconnect import _render_preview
from ui.context import AppContext


class FullPublicIdentifierTests(unittest.TestCase):
    def test_returns_full_canonical_public_key(self):
        address = base58.b58encode(bytes(range(32))).decode("ascii")
        self.assertEqual(full_public_id(address, size=32), address)
        self.assertNotIn("…", full_public_id(address, size=32))

    def test_returns_full_canonical_signature(self):
        signature = base58.b58encode(bytes(range(64))).decode("ascii")
        self.assertEqual(full_public_id(signature, size=64), signature)
        self.assertNotIn("…", full_public_id(signature, size=64))

    def test_rejects_wrong_length_and_malformed_identifiers(self):
        self.assertEqual(full_public_id("not-an-address", size=32), "<redacted>")
        self.assertEqual(full_public_id("1" * 32, size=64), "<redacted>")

    def test_walletconnect_preview_shows_full_recipient_and_token_mint(self):
        recipient = base58.b58encode(bytes(range(32))).decode("ascii")
        mint = base58.b58encode(bytes(reversed(range(32)))).decode("ascii")
        text = _render_preview(AppContext(page=Mock(), session={}), {"simulation": {
            "sol_changes": [{"account": recipient, "delta_sol": 1}],
            "token_changes": [{"account": recipient, "mint": mint, "delta_amount": 2}],
        }})
        self.assertIn(recipient, text)
        self.assertIn(mint, text)


if __name__ == "__main__":
    unittest.main()
