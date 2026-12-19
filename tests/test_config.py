import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mijia_mcp.config import DEFAULT_DENY, load_config


class ControlConfigTests(unittest.TestCase):
    def load(self, text=None):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            if text is not None:
                path.write_text(text, encoding="utf-8")
            with patch.dict(
                "os.environ",
                {"MIJIA_MCP_STATE_DIR": directory, "MIJIA_MCP_CONFIG": str(path)},
            ):
                return load_config().control

    def test_generated_and_omitted_settings_keep_defaults(self):
        for text in (None, "", "[control]\n"):
            with self.subTest(text=text):
                control = self.load(text)
                self.assertFalse(control.enabled)
                self.assertFalse(control.allow_dangerous)
                self.assertTrue(control.allow_scenes)
                self.assertEqual(control.allow, [])
                self.assertEqual(control.deny, DEFAULT_DENY)

    def test_explicit_values_are_preserved(self):
        control = self.load(
            '[control]\nenabled = true\nallow_dangerous = true\nallow_scenes = false\n'
            'allow = ["卧室灯"]\ndeny = []\n'
        )
        self.assertTrue(control.enabled)
        self.assertTrue(control.allow_dangerous)
        self.assertFalse(control.allow_scenes)
        self.assertEqual(control.allow, ["卧室灯"])
        self.assertEqual(control.deny, [])
        self.assertFalse(self.load("[control]\nenabled = false\n").enabled)

    def test_non_boolean_control_flags_are_rejected(self):
        for key in ("enabled", "allow_dangerous", "allow_scenes"):
            for value in ('"false"', '"true"', "0", "1", "[]"):
                with self.subTest(key=key, value=value):
                    with self.assertRaisesRegex(ValueError, rf"control\.{key}\b"):
                        self.load(f"[control]\n{key} = {value}\n")

    def test_invalid_allow_and_deny_are_rejected(self):
        for key in ("allow", "deny"):
            for value in ('"*"', '["卧室灯", 1]', "false"):
                with self.subTest(key=key, value=value):
                    with self.assertRaisesRegex(ValueError, rf"control\.{key}\b"):
                        self.load(f"[control]\n{key} = {value}\n")

    def test_non_table_control_is_rejected(self):
        with self.assertRaisesRegex(ValueError, r"\[control\]"):
            self.load('control = "disabled"\n')
