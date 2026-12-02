import unittest

from ledger import transfer


class TransferTest(unittest.TestCase):
    def test_transfer_moves_cents(self):
        self.assertEqual(transfer({"a": 5000, "b": 0}, "a", "b", "12.34"), {"a": 3766, "b": 1234})

    def test_transfer_does_not_mutate_input(self):
        balances = {"a": 100}
        transfer(balances, "a", "b", "1")
        self.assertEqual(balances, {"a": 100})

    def test_non_positive_amount_is_rejected(self):
        for amount in ("0", "-1"):
            with self.subTest(amount=amount), self.assertRaisesRegex(ValueError, "positive"):
                transfer({"a": 100}, "a", "b", amount)

    def test_insufficient_funds_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "insufficient"):
            transfer({"a": 100}, "a", "b", "2")
