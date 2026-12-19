import ast
from contextlib import contextmanager
import io
import logging
import runpy
from types import SimpleNamespace
import unittest
from pathlib import Path
from unittest.mock import Mock, patch


SOURCE = Path(__file__).parents[1] / "src" / "main.py"
FLET_LOGGERS = ("flet", "flet_transport", "flet_object_patch", "flet_controls", "flet_components", "flet_web")
HTTP_LOGGERS = ("httpx", "httpcore", "httpcore.connection", "httpcore.http11", "httpcore.http2", "httpcore.proxy")


@contextmanager
def debug_output():
    root = logging.getLogger()
    loggers = [root, *(logging.getLogger(name) for name in FLET_LOGGERS + HTTP_LOGGERS)]
    levels = [logger.level for logger in loggers]
    factory = logging.getLogRecordFactory()
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    root.addHandler(handler)
    try:
        for logger in loggers:
            logger.setLevel(logging.DEBUG)
        yield stream
    finally:
        logging.setLogRecordFactory(factory)
        root.removeHandler(handler)
        handler.close()
        for logger, level in zip(loggers, levels):
            logger.setLevel(level)


def load_configurer():
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    node = next(
        item for item in tree.body
        if isinstance(item, ast.FunctionDef) and item.name == "_configure_transport_logging"
    )
    module = ast.Module(body=[node], type_ignores=[])
    namespace = {"logging": logging}
    exec(compile(module, str(SOURCE), "exec"), namespace)
    return namespace[node.name]


class TransportLoggingTests(unittest.TestCase):
    def test_blocks_transport_debug_and_httpx_info_but_keeps_first_party_debug(self):
        configure = load_configurer()
        names = ("httpx", "httpcore", "httpcore.connection", "httpcore.http11",
                 "httpcore.http2", "httpcore.proxy", "wallet.first_party")
        loggers = {name: logging.getLogger(name) for name in names}
        old_levels = {name: item.level for name, item in loggers.items()}
        with debug_output():
            for item in loggers.values():
                item.setLevel(logging.NOTSET)
            loggers["wallet.first_party"].setLevel(logging.DEBUG)
            configure()
            self.assertGreater(loggers["httpx"].getEffectiveLevel(), logging.INFO)
            self.assertGreater(loggers["httpcore"].getEffectiveLevel(), logging.DEBUG)
            for name in names[2:6]:
                self.assertGreater(loggers[name].getEffectiveLevel(), logging.DEBUG, name)
            self.assertEqual(loggers["wallet.first_party"].getEffectiveLevel(), logging.DEBUG)
            self.assertTrue(loggers["wallet.first_party"].isEnabledFor(logging.DEBUG))
            loggers["wallet.first_party"].setLevel(old_levels["wallet.first_party"])

    def test_flet_general_logger_keeps_level_but_filters_unsafe_records(self):
        configure = load_configurer()
        logger = logging.getLogger("flet")
        old_level = logger.level
        old_effective = logger.getEffectiveLevel()
        old_factory = logging.getLogRecordFactory()
        try:
            logger.setLevel(logging.NOTSET)
            configure()
            self.assertEqual(logger.level, logging.NOTSET)
            self.assertEqual(logger.getEffectiveLevel(), old_effective)
            factory = logging.getLogRecordFactory()
            configure()
            self.assertIs(logging.getLogRecordFactory(), factory)
            sink = io.StringIO()
            handler = logging.StreamHandler(sink)
            logger.addHandler(handler)
            logger.setLevel(logging.DEBUG)
            try:
                logger.error("secret payload %s", "synthetic-secret", exc_info=(ValueError, ValueError("synthetic-secret"), None))
            finally:
                logger.removeHandler(handler)
                handler.close()
            result = sink.getvalue()
            self.assertIn("Flet/HTTP diagnostic suppressed", result)
            self.assertFalse("synthetic-secret" in result, "Flet emitted sensitive text")
            self.assertNotIn("Traceback", result)
        finally:
            logger.setLevel(old_level)
            logging.setLogRecordFactory(old_factory)

    def test_transport_warning_and_error_are_sanitized_before_direct_and_root_handlers(self):
        configure = load_configurer()
        root = logging.getLogger()
        secret = "payload-secret-marker"
        direct = io.StringIO()
        handler = logging.StreamHandler(direct)
        with debug_output() as propagated:
            configure()
            self.assertEqual(root.level, logging.DEBUG)
            for name in ("flet_transport", "flet.synthetic_child", "httpx"):
                logger = logging.getLogger(name)
                logger.addHandler(handler)
                try:
                    for level in (logging.WARNING, logging.ERROR):
                        try:
                            raise ValueError(secret)
                        except ValueError:
                            logger.log(level, "request %s", secret, exc_info=True, stack_info=True)
                finally:
                    logger.removeHandler(handler)
        handler.close()
        for stream in (direct, propagated):
            rendered = stream.getvalue()
            self.assertFalse(secret in rendered, "a handler received sensitive transport data")
            self.assertEqual(rendered.count("Flet/HTTP diagnostic suppressed"), 6)
            self.assertNotIn("Traceback", rendered)
            self.assertNotIn("Stack (most recent call last)", rendered)

    def test_configuration_is_idempotent(self):
        configure = load_configurer()
        with debug_output():
            configure()
            levels = {name: logging.getLogger(name).level for name in FLET_LOGGERS + HTTP_LOGGERS}
            configure()
            self.assertEqual(levels, {name: logging.getLogger(name).level for name in levels})

    def test_configured_before_flet_start_with_application_debug_intact(self):
        import flet

        def check_on_start(_main):
            self.assertTrue(logging.getLogger("flet").isEnabledFor(logging.DEBUG))
            for name in FLET_LOGGERS[1:]:
                self.assertFalse(logging.getLogger(name).isEnabledFor(logging.DEBUG), name)
            self.assertTrue(logging.getLogger("ui.synthetic_test").isEnabledFor(logging.DEBUG))

        with debug_output(), patch.object(flet, "run", side_effect=check_on_start) as start:
            runpy.run_path(str(SOURCE), run_name="__main__")
        start.assert_called_once()

    def test_flet_control_patch_retains_value_without_logging_it(self):
        from flet.controls.base_control import BaseControl
        from flet.controls.object_patch import ObjectPatch

        marker = "synthetic-control-value!"
        with debug_output() as output:
            load_configurer()()
            diff, _, _ = ObjectPatch.from_diff({"value": "before"}, {"value": marker}, BaseControl)
            logging.getLogger("ui.synthetic_test").debug("Safe application DEBUG")
        self.assertTrue(marker in repr(diff.to_message()), "the object patch lost its payload")
        self.assertFalse(marker in output.getvalue(), "the object patch logged the payload")
        self.assertIn("Safe application DEBUG", output.getvalue())


class FletTransportRuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def test_clipboard_frame_retains_value_without_logging_it(self):
        from flet.controls.services.clipboard import Clipboard
        from flet.messaging.flet_socket_server import FletSocketServer
        from flet.messaging.protocol import ClientAction, ClientMessage

        marker = "synthetic-clipboard-value!"
        queue = Mock()
        conn = SimpleNamespace(_FletSocketServer__send_queue=queue)

        async def send(_clipboard, method, args):
            FletSocketServer.send_message(conn, ClientMessage(ClientAction.INVOKE_METHOD, {"name": method, "args": args}))

        with debug_output() as output, patch.object(Clipboard, "_invoke_method", send):
            load_configurer()()
            await Clipboard().set(marker)
        queue.put_nowait.assert_called_once()
        self.assertTrue(marker.encode() in queue.put_nowait.call_args.args[0], "the frame lost its payload")
        self.assertFalse(marker in output.getvalue(), "the Flet transport logged the clipboard payload")


if __name__ == "__main__":
    unittest.main()
