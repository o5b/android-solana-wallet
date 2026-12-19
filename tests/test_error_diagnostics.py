import json
import traceback
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from solana.diagnostics import submission_failure
from solana.wc2_relay import RelayClient, RelayError


MARKER = "synthetic-error-detail!"


class RelayErrorTests(unittest.IsolatedAsyncioTestCase):
    async def test_transport_error_keeps_type_and_drops_sensitive_traceback(self):
        for exc_type, message in ((ConnectionError, "Relay connection failed"),
                                  (TimeoutError, "Relay request timed out")):
            with self.subTest(category=exc_type.__name__):
                client = SimpleNamespace(_ws=object(), _next_id=1, _pending={},
                                         _send_raw=AsyncMock(side_effect=exc_type(MARKER)))
                with self.assertNoLogs("solana.wc2_relay", level="DEBUG"):
                    try:
                        await RelayClient._request(client, "stub_method", {})
                    except Exception as exc:
                        self.assertIs(type(exc), exc_type)
                        self.assertEqual(str(exc), message)
                        self.assertFalse(MARKER in "".join(traceback.format_exception(exc)))
                    else:
                        self.fail("Expected a transport exception")
                self.assertFalse(client._pending)

    async def test_rpc_error_preserves_internal_payload_without_exposing_it_in_traceback(self):
        raw = {"code": -32002, "message": MARKER, "data": {"detail": MARKER}}
        client = SimpleNamespace(_ws=object(), _next_id=1, _pending={})

        async def fail(frame):
            client._pending.pop(frame["id"]).set_result({"error": raw})

        client._send_raw = fail
        try:
            await RelayClient._request(client, "stub_method", {})
        except RelayError as exc:
            self.assertIs(exc.rpc_error, raw)
            self.assertFalse(MARKER in "".join(traceback.format_exception(exc)))
        else:
            self.fail("Expected a RelayError")


class SubmissionErrorTests(unittest.TestCase):
    def test_only_known_integer_metadata_crosses_the_diagnostic_boundary(self):
        raw = {"jsonrpc": "2.0", "id": 1, "error": {"code": -32002, "message": MARKER, "data": {
            "unitsConsumed": 120, "numSlotsBehind": 2, "logs": [MARKER], "err": {"detail": MARKER},
        }}}
        safe = submission_failure(raw)
        self.assertEqual(safe, {"jsonrpc": "2.0", "id": 1, "error": {
            "code": -32002, "message": "Transaction submission failed",
            "data": {"unitsConsumed": 120, "numSlotsBehind": 2},
        }})
        self.assertFalse(MARKER in json.dumps(safe))
        self.assertEqual(raw["error"]["data"]["logs"], [MARKER])

    def test_rejects_non_integer_or_out_of_range_metadata_and_keeps_container_shape(self):
        for raw, expected in (({"unitsConsumed": True, "numSlotsBehind": -1}, {}),
                              ({"unitsConsumed": MARKER, "numSlotsBehind": 1 << 64}, {}),
                              ([MARKER], []), (MARKER, "<redacted>")):
            with self.subTest(type=type(raw).__name__):
                self.assertEqual(submission_failure({"error": {"data": raw}})["error"]["data"], expected)


if __name__ == "__main__":
    unittest.main()