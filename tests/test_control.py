import unittest
from unittest.mock import Mock

from mijia_mcp.control import Spec, control_device_impl, run_action_impl, set_property_impl
from mijia_mcp.devices import Device
from mijia_mcp.errors import MijiaMCPError


DID = "test.lamp"
POWER = {"did": DID, "siid": 2, "piid": 1}
BRIGHTNESS = {"did": DID, "siid": 2, "piid": 2}
TOGGLE = {"did": DID, "siid": 2, "aiid": 1}


class WriteReceiptTests(unittest.TestCase):
    def setUp(self):
        self.api = Mock()
        self.safety = Mock()
        self.device = Device(did=DID, name="模拟灯")
        self.specs = Mock()
        self.specs.get.return_value = Spec({
            "properties": [
                {"name": "on", "type": "bool", "rw": "rw", "method": {"siid": 2, "piid": 1}},
                {"name": "brightness", "type": "uint", "rw": "rw", "range": [1, 65535, 1],
                 "method": {"siid": 2, "piid": 2}},
            ],
            "actions": [{"name": "toggle", "method": {"siid": 2, "aiid": 1}}],
        })

    def set_power_and_brightness(self):
        return control_device_impl(
            self.api, self.specs, self.safety, self.device,
            {"power": True, "brightness": 65535},
        )

    def test_batch_matches_properties_independent_of_order(self):
        self.api.set_devices_prop.return_value = [dict(BRIGHTNESS, code=0), dict(POWER, code=0)]
        result = self.set_power_and_brightness()
        self.assertTrue(result["ok"])
        self.assertNotIn("note", result)
        self.api.set_devices_prop.assert_called_once_with([
            dict(POWER, value=True), dict(BRIGHTNESS, value=65535),
        ])
        self.assertEqual(self.safety.audit.call_args.kwargs["result"], "ok")

    def test_single_code_one_is_accepted_but_not_confirmed(self):
        self.api.set_devices_prop.return_value = dict(BRIGHTNESS, code=1)
        result = set_property_impl(self.api, self.specs, self.safety, self.device, "brightness", 65535)
        self.assertTrue(result["ok"])
        self.assertIn("无法确认", result["note"])
        self.assertEqual(self.safety.audit.call_args.kwargs["result"], "accepted_unconfirmed")

    def test_invalid_batch_receipts_never_report_success(self):
        good_power = dict(POWER, code=0)
        good_brightness = dict(BRIGHTNESS, code=0)
        cases = {
            "empty": [],
            "partial": [good_power],
            "extra": [good_power, good_brightness, {"code": 0}],
            "duplicate": [good_power, good_power],
            "different device": [good_power, dict(good_brightness, did="other")],
            "missing identity": [good_power, {"code": 0}],
            "invalid identity type": [good_power, dict(good_brightness, piid=2.0)],
            "malformed item": [good_power, None],
            "invalid code type": [good_power, dict(BRIGHTNESS, code=False)],
            "missing code": [good_power, BRIGHTNESS],
            "error code": [good_power, dict(BRIGHTNESS, code=-1)],
        }
        for name, receipt in cases.items():
            with self.subTest(name=name):
                self.api.set_devices_prop.reset_mock()
                self.safety.audit.reset_mock()
                self.api.set_devices_prop.return_value = receipt
                with self.assertRaisesRegex(MijiaMCPError, "回读"):
                    self.set_power_and_brightness()
                self.api.set_devices_prop.assert_called_once()
                self.safety.audit.assert_called_once()
                self.assertTrue(self.safety.audit.call_args.kwargs["result"].startswith("failed:"))

    def test_empty_action_receipt_is_rejected(self):
        self.api.run_action.return_value = []
        with self.assertRaisesRegex(MijiaMCPError, "回执"):
            run_action_impl(self.api, self.specs, self.safety, self.device, "toggle")
        self.api.run_action.assert_called_once_with(TOGGLE)
        self.assertTrue(self.safety.audit.call_args.kwargs["result"].startswith("failed:"))

    def test_valid_action_receipt_is_preserved(self):
        self.api.run_action.return_value = dict(TOGGLE, code=1)
        result = run_action_impl(self.api, self.specs, self.safety, self.device, "toggle")
        self.assertTrue(result["ok"])
        self.assertIn("无法确认", result["note"])
        self.assertEqual(self.safety.audit.call_args.kwargs["result"], "accepted_unconfirmed")
