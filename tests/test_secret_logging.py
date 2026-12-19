"""Offline output regressions. Only the AST checks run without app dependencies."""

import ast
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch


SRC = Path(__file__).resolve().parents[1] / "src"


class OutputSourceTests(unittest.TestCase):
    def test_setup_migration_failure_uses_unlock_dialog_error(self):
        tree = ast.parse((SRC / "ui/security_gate.py").read_text(encoding="utf8"))
        setup = next(node for node in tree.body if isinstance(node, ast.AsyncFunctionDef)
                     and node.name == "show_setup_dialog")
        confirm = next(node for node in ast.walk(setup) if isinstance(node, ast.AsyncFunctionDef)
                       and node.name == "confirm")
        source = ast.unparse(confirm)
        self.assertIn("await _show_unlock_dialog(ctx, ctx.t('storage_failed'))", source)
        self.assertNotIn("page.show_dialog(flet.AlertDialog", source)

    def test_sensitive_diagnostics(self):
        files = (
            "solana/create_wallet solana/balance solana/spl_token solana/transfer_sol "
            "solana/walletconnect solana/wc2_relay solana/transaction_history "
            "solana/swap solana/simulation solana/liquid_staking solana/nft "
            "solana/prices solana/spam_filter ui/app ui/security_gate ui/components/balance "
            "ui/components/wallet_create ui/components/transfer ui/components/swap "
            "ui/components/staking ui/components/walletconnect ui/components/devtools "
            "ui/components/nft ui/components/priority_fee"
        )
        violations = []
        for name in files.split():
            tree = ast.parse((SRC / (name + ".py")).read_text(encoding="utf8"))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                func = ast.unparse(node.func)
                if func == "print" and any(not isinstance(x, ast.Constant) for x in node.args):
                    violations.append((name, node.lineno))
                if func.startswith(("log.", "logger.", "logging.")) and func.split(".")[-1] in (
                        "debug", "info", "warning", "error", "exception", "critical"):
                    if (func.endswith(".exception") or node.keywords
                            or not isinstance(node.args[0], ast.Constant)
                            or any(not isinstance(x, ast.Call) or ast.unparse(x.func) != "len"
                                   for x in node.args[1:])):
                        violations.append((name, node.lineno))
                if func in ("traceback.format_exc", "traceback.print_exc", "pprint.pp", "pprint.pprint"):
                    violations.append((name, node.lineno))
        self.assertEqual(violations, [], f"unsafe diagnostic calls: {len(violations)}")

    def test_import_and_normal_errors(self):
        for name in ("solana/create_wallet", "ui/components/transfer", "ui/components/swap",
                     "ui/components/staking", "ui/components/walletconnect", "ui/components/balance"):
            tree = ast.parse((SRC / (name + ".py")).read_text(encoding="utf8"))
            for node in ast.walk(tree):
                if name == "solana/create_wallet" and isinstance(node, ast.Assign):
                    if ast.unparse(node.targets[0]) in ("error", "error_text"):
                        self.assertNotIsInstance(node.value, ast.JoinedStr)
                if isinstance(node, ast.keyword) and node.arg == "err":
                    self.assertTrue(ast.unparse(node.value).startswith("ctx.t("),
                                    f"unchecked error at {name}:{node.lineno}")


@unittest.skipUnless(sys.version_info[:2] == (3, 12), "requires project Python 3.12")
class OutputRuntimeTests(unittest.IsolatedAsyncioTestCase):
    marker = "ZQX!synthetic!XQZ"

    def setUp(self):
        from ui.context import AppContext
        self.page = Mock()
        self.page.shared_preferences = AsyncMock()
        self.ctx = AppContext(page=self.page, session={})
        self.stream = StringIO()
        self.enterContext(redirect_stdout(self.stream))
        self.enterContext(redirect_stderr(self.stream))
        self.capture = self.enterContext(self.assertLogs(level="DEBUG"))

    def tearDown(self):
        self.assertClean(self.stream.getvalue(), *self.capture.output)
        for record in self.capture.records:
            self.assertFalse(record.exc_info)
            self.assertClean(repr(record.args))

    def assertClean(self, *parts):
        for part in parts:
            self.assertFalse(any(token in part for token in
                                 (self.marker, self.marker[:4], self.marker[-4:], "Traceback (")),
                             "sensitive data or traceback in output")

    async def test_invalid_import(self):
        from solana import create_wallet
        with patch.object(create_wallet.mnemonic, "Mnemonic") as mnemo:
            mnemo.return_value.to_seed.side_effect = ValueError(self.marker)
            for value in (self.marker, self.marker.ljust(64, "!"), self.marker.ljust(88, "!"),
                          " ".join([self.marker] * 3), " ".join([self.marker] * 12)):
                result = create_wallet.create_solana_wallet(value)
                self.assertEqual(len(result), 6)
                self.assertTrue(result[-1])
                self.assertClean(result[-1])
        self.assertTrue(any("words=12" in line for line in self.capture.output))

    async def test_storage_read_diagnostics_and_failed_save(self):
        from ui.components import balance, devtools, wallet_create
        sp = self.page.shared_preferences
        wallet = dict.fromkeys(("words", "private_key_hex", "secret_key_base58",
                                "address_base58", "name"), self.marker)
        sp.get_keys.return_value = ["wallet.1", "wc.identity", self.marker]
        sp.get.return_value = json.dumps(wallet)
        self.assertEqual(len(await balance.get_storage_data(self.ctx)), 3)
        self.assertTrue(any("records=3" in line for line in self.capture.output))
        panel = SimpleNamespace(controls=[])
        self.ctx.controls["el_dev_storage_page"] = panel
        await devtools.dev_storage_enter(self.ctx)
        for row in panel.controls[0].controls:
            self.assertClean(row.controls[-1].value)
        sp.set.side_effect = RuntimeError(self.marker)
        with patch.object(self.ctx, "encrypt_for_storage", side_effect=RuntimeError(self.marker)):
            self.assertFalse(await wallet_create._save_wallet(self.ctx, "wallet.1", wallet))
        self.assertClean(self.page.show_dialog.call_args.args[0].title.value)
        sp.set.assert_not_awaited()
        with patch.object(self.ctx, "encrypt_for_storage", return_value={}):
            self.assertFalse(await wallet_create._save_wallet(self.ctx, "wallet.1", wallet))
        self.assertClean(self.page.show_dialog.call_args.args[0].title.value)

    async def test_pair_failure(self):
        from ui.components import walletconnect
        from solana.wc2_relay import RelayError
        failure = RelayError({"message": self.marker})
        self.assertClean(str(failure), repr(failure))
        client = SimpleNamespace(pair=AsyncMock(side_effect=RuntimeError(self.marker)))
        self.ctx.controls["wc_uri_input"] = SimpleNamespace(value="wc:" + self.marker)
        with patch.object(walletconnect, "_ensure_client", AsyncMock(return_value=client)):
            await walletconnect.wc_connect_click(self.ctx, None)
        self.assertClean(self.page.show_dialog.call_args.args[0].title.value)

    async def test_reflected_rpc_failure(self):
        from solana import balance
        response = Mock(status_code=503, text=self.marker, headers={"x-test": self.marker})
        with patch.object(balance.httpx, "AsyncClient") as client:
            client.return_value.__aenter__.return_value.post = AsyncMock(return_value=response)
            await balance.get_sol_balance(self.marker, self.marker)
        self.assertTrue(any("get_sol_balance" in line for line in self.capture.output))
        from solana.diagnostics import submission_failure
        error = {"code": -32002, "message": self.marker, "data": {"logs": [self.marker]}}
        result = submission_failure({"jsonrpc": "2.0", "id": 1, "error": error})
        self.assertEqual(result["error"]["code"], -32002)
        self.assertClean(json.dumps(result))

    async def test_recovery_form_uses_localized_failure(self):
        from ui.components import wallet_create
        self.ctx.controls.update(view_pop=None, navbar=None)
        # Record handlers at construction, without a Flet session.
        button = wallet_create.flet.OutlinedButton
        with patch.object(wallet_create.flet, "OutlinedButton", wraps=button) as buttons:
            _, recovery, _ = await wallet_create.build_wallet_pages(self.ctx)
        recover = next(call.kwargs["on_click"] for call in buttons.call_args_list
                       if call.kwargs["on_click"].__name__ == "recover_solana_wallet_button")
        recovery.controls[3].controls[0].value = self.marker
        for lang in ("en", "ru"):
            self.ctx.lang = lang
            await recover(None)
            message = recovery.controls[-1].content.content.controls[-1].value
            self.assertClean(message)
            self.assertEqual(message, self.ctx.t("invalid_secret"))
        self.page.shared_preferences.set.assert_not_awaited()

    async def test_quote_failure_without_swap_or_network(self):
        from ui.components import swap
        self.page.push_route = AsyncMock()
        panel = SimpleNamespace(controls=[])
        self.ctx.controls["el_swap_page"] = panel
        data = {"network": swap._MAINNET, "wallet_data": {"address_base58": self.marker}}
        event = SimpleNamespace(control=SimpleNamespace(data=data))
        with patch.object(self.ctx, "has_wallet_private_key", return_value=True), \
                patch.object(swap.flet, "ElevatedButton", wraps=swap.flet.ElevatedButton) as buttons:
            await swap.go_to_swap_page_click(self.ctx, event)
        quote = buttons.call_args_list[0].kwargs["on_click"]
        panel.controls[2].controls[0].value = "1"
        with patch.object(swap, "jup_get_quote", AsyncMock(side_effect=RuntimeError(self.marker))):
            await quote(None)
        message = panel.controls[-1].controls[0].value
        self.assertClean(message)
        self.assertIn(self.ctx.t("check_quote"), message)

    async def test_relay_callback_and_request_diagnostics(self):
        from solana.wc2_relay import RelayClient
        from ui.components import walletconnect
        relay = SimpleNamespace(_reply_ack=AsyncMock(), on_event=AsyncMock(side_effect=ValueError(self.marker)))
        await RelayClient._on_subscription(relay, {"params": {"data": {
            "topic": self.marker, "message": self.marker,
        }}})
        relay.on_event.assert_awaited_once()
        self.assertTrue(any("callback failed" in line for line in self.capture.output))
        session = {"symkey": self.marker, "nested": {"key": self.marker}}
        request = {"id": 1, "method": "solana_signMessage", "params": {"message": self.marker}}
        preview = {"preview_error": self.marker, "simulation": {"logs": [self.marker], "status": "error"}}
        with patch.object(walletconnect, "get_experience", AsyncMock(return_value="developer")):
            await walletconnect._on_request(self.ctx, session, request, preview)
        dialog = self.page.show_dialog.call_args.args[0]
        self.assertClean(*(control.value for control in dialog.content.controls))
        self.assertTrue(dialog.actions[-1].disabled)
