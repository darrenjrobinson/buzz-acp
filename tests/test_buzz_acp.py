import importlib.util
import json
import os
from pathlib import Path
import sys
import threading
import unittest
from unittest import mock


MODULE_PATH = Path(__file__).parents[1] / "buzz-acp.py"


def load_module(name="buzz_acp_test"):
    spec = importlib.util.spec_from_file_location(name, MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class AccountConfigTests(unittest.TestCase):
    def test_legacy_account_config_preserves_existing_defaults(self):
        module = load_module()
        config = module._load_account_config({})

        self.assertIsNone(config.account)
        self.assertIsNone(config.private_key)
        self.assertEqual(config.session_key, "agent:main:buzz:marvin")
        self.assertEqual(config.agent_name, "Marvin")

    def test_named_account_selects_only_account_scoped_values(self):
        module = load_module()
        config = module._load_account_config({
            "BUZZ_ACCOUNT": "sure",
            "BUZZ_PRIVATE_KEY": "wrong-legacy-key",
            "OPENCLAW_SESSION_KEY": "wrong-legacy-session",
            "OPENCLAW_AGENT_NAME": "Wrong Legacy Name",
            "BUZZ_SURE_PRIVATE_KEY": "sure-key",
            "OPENCLAW_SURE_SESSION_KEY": "agent:sure:buzz:sure",
            "OPENCLAW_SURE_AGENT_NAME": "Sure",
        })

        self.assertEqual(config.account, "sure")
        self.assertEqual(config.private_key, "sure-key")
        self.assertEqual(config.session_key, "agent:sure:buzz:sure")
        self.assertEqual(config.agent_name, "Sure")

    def test_named_account_does_not_fall_back_to_legacy_identity(self):
        module = load_module()
        with self.assertRaisesRegex(ValueError, "BUZZ_SURE_PRIVATE_KEY"):
            module._load_account_config({
                "BUZZ_ACCOUNT": "sure",
                "BUZZ_PRIVATE_KEY": "legacy-key",
                "OPENCLAW_SESSION_KEY": "legacy-session",
                "OPENCLAW_AGENT_NAME": "Legacy",
            })

    def test_post_uses_selected_key_and_scrubs_all_scoped_keys(self):
        module = load_module()
        config = module.AccountConfig(
            account="sure",
            private_key="sure-secret",
            session_key="agent:sure:buzz:sure",
            agent_name="Sure",
        )
        env = {
            "BUZZ_PRIVATE_KEY": "legacy-secret",
            "BUZZ_MAIN_PRIVATE_KEY": "main-secret",
            "BUZZ_SURE_PRIVATE_KEY": "sure-secret",
        }
        with mock.patch.object(module, "ACCOUNT_CONFIG", config), \
                mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(module.subprocess, "run") as run:
            run.return_value.returncode = 0
            self.assertTrue(module._post_to_buzz("a" * 36, "hello"))

        child_env = run.call_args.kwargs["env"]
        self.assertEqual(child_env["BUZZ_PRIVATE_KEY"], "sure-secret")
        self.assertNotIn("BUZZ_MAIN_PRIVATE_KEY", child_env)
        self.assertNotIn("BUZZ_SURE_PRIVATE_KEY", child_env)

    def test_legacy_post_preserves_inherited_environment(self):
        module = load_module()
        config = module.AccountConfig(
            account=None,
            private_key="legacy-secret",
            session_key="legacy-session",
            agent_name="Legacy",
        )
        with mock.patch.object(module, "ACCOUNT_CONFIG", config), \
                mock.patch.dict(os.environ, {"BUZZ_PRIVATE_KEY": "legacy-secret"}, clear=True), \
                mock.patch.object(module.subprocess, "run") as run:
            run.return_value.returncode = 0
            module._post_to_buzz("a" * 36, "hello")

        self.assertEqual(run.call_args.kwargs["env"]["BUZZ_PRIVATE_KEY"], "legacy-secret")

    def test_account_name_has_stable_env_prefix(self):
        module = load_module()
        self.assertEqual(module._account_env_prefix("team-sure_2"), "TEAM_SURE_2")
        with self.assertRaises(ValueError):
            module._account_env_prefix("sure account")

    def test_account_name_is_trimmed_before_scoped_lookup(self):
        module = load_module()
        config = module._load_account_config({
            "BUZZ_ACCOUNT": " sure ",
            "BUZZ_SURE_PRIVATE_KEY": "sure-key",
            "OPENCLAW_SURE_SESSION_KEY": "agent:sure:buzz:sure",
            "OPENCLAW_SURE_AGENT_NAME": "Sure",
        })

        self.assertEqual(config.account, "sure")
        self.assertEqual(config.private_key, "sure-key")

    def test_named_post_does_not_leak_account_keys_to_cli(self):
        module = load_module()
        config = module.AccountConfig(
            account="sure",
            private_key="sure-secret",
            session_key="agent:sure:buzz:sure",
            agent_name="Sure",
        )
        env = {
            "BUZZ_PRIVATE_KEY": "sure-secret",
            "BUZZ_MAIN_PRIVATE_KEY": "main-secret",
            "BUZZ_SURE_PRIVATE_KEY": "sure-secret",
            "BUZZ_SURE_BACKUP_PRIVATE_KEY": "backup-secret",
        }
        with mock.patch.object(module, "ACCOUNT_CONFIG", config), \
                mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(module.subprocess, "run") as run:
            run.return_value.returncode = 0
            module._post_to_buzz("a" * 36, "hello")

        child_env = run.call_args.kwargs["env"]
        self.assertEqual(child_env["BUZZ_PRIVATE_KEY"], "sure-secret")
        self.assertFalse(any(name.endswith("_PRIVATE_KEY") and name != "BUZZ_PRIVATE_KEY"
                             for name in child_env))

    def test_openclaw_request_uses_selected_session_key(self):
        module = load_module()
        module.SESSION_KEY = "agent:sure:buzz:sure"
        module._sessions.clear()

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def __iter__(self):
                return iter([b'data: {"choices":[{"delta":{"content":"ok"}}]}\n',
                             b"data: [DONE]\n"])

        with mock.patch.object(module, "urlopen", return_value=Response()) as urlopen, \
                mock.patch.object(module, "_notify"):
            reply = module._call_openclaw("session-1", "hello", "system", threading.Event())

        payload = json.loads(urlopen.call_args.args[0].data)
        self.assertEqual(payload["session_key"], "agent:sure:buzz:sure")
        self.assertEqual(reply, "ok")

    def test_existing_context_and_message_parsing(self):
        module = load_module()
        event_id = "b" * 64
        prompt = (
            "[Context]\nScope: channel\n"
            "Channel: Main (#12345678-1234-1234-1234-123456789abc)\n"
            f"Reply to: {event_id}\n\n"
            "[Event]\nFrom: user\nContent: hello Buzz"
        )

        context = module._parse_context(prompt)
        self.assertEqual(context["channel_id"], "12345678-1234-1234-1234-123456789abc")
        self.assertEqual(context["reply_to"], event_id)
        self.assertEqual(module._extract_user_message(prompt), "hello Buzz")


if __name__ == "__main__":
    unittest.main()
