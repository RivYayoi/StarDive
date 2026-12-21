"""Exercise the packaged account bridge without a real session or network."""
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(sys.executable).parents[2]))
import bridge


class AccountTests(unittest.TestCase):
    def cli(self, **reply):
        result = SimpleNamespace(returncode=0 if reply.get("ok") else 3,
                                 stdout=json.dumps(reply).encode())
        return patch.object(bridge.sp, "run", return_value=result)

    def test_missing_or_expired_session(self):
        for error, expired in [
            ("not signed in to Raixis; run `stardive login`", False),
            ("Raixis session expired; run `stardive login` again", True),
        ]:
            with self.cli(ok=False, authenticated=False, error=error):
                account = bridge.run({"op": "whoami"})
                self.assertFalse(account["signed"])
                self.assertEqual(account.get("expired", False), expired)
                with self.assertRaisesRegex(bridge.Failure, "登录"):
                    bridge.allowed_account()

    def test_lookup_failure_is_not_logout(self):
        with self.cli(ok=False, authenticated=False, error="connection timeout"):
            with self.assertRaisesRegex(bridge.Failure, "未能验证"):
                bridge.run({"op": "whoami"})

    def test_zero_balance_still_signed_in_but_cannot_submit(self):
        with self.cli(ok=True, authenticated=True, display_name="Sample", credits=0):
            self.assertEqual(bridge.run({"op": "whoami"}),
                             dict(signed=True, name="Sample", credits=0, debt=0))
            with self.assertRaisesRegex(bridge.Failure, "积分不足"):
                bridge.allowed_account()

    def test_positive_balance(self):
        with self.cli(ok=True, authenticated=True, display_name="Sample", credits=321):
            self.assertEqual(bridge.run({"op": "whoami"})["credits"], 321)
            bridge.allowed_account()


if __name__ == "__main__":
    unittest.main()
