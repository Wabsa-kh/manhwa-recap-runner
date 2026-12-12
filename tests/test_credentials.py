import ctypes
import os
import sys
import unittest
from unittest.mock import Mock, patch

from recap import credentials


class CredentialsTest(unittest.TestCase):
    def test_environment_has_priority_without_vault_access(self):
        with patch.dict(os.environ, {"NVIDIA_API_KEY": "  synthetic-key  "}), patch.object(credentials, "_vault") as vault:
            self.assertEqual(credentials.get_key(), "synthetic-key")
            vault.assert_not_called()

    def test_empty_environment_is_supported_on_linux(self):
        with patch.dict(os.environ, {"NVIDIA_API_KEY": ""}), patch.object(sys, "platform", "linux"), patch.object(credentials, "_vault") as vault:
            self.assertEqual(credentials.get_key(), "")
            vault.assert_not_called()

    def test_windows_round_trip_against_mock_api(self):
        api = Mock()
        held = {}

        def write(pointer, flags):
            item = ctypes.cast(pointer, credentials.CredPtr).contents
            self.assertEqual((item.TargetName, item.Type, item.Persist), (credentials.TARGET, 1, 2))
            held["data"] = ctypes.string_at(item.CredentialBlob, item.CredentialBlobSize)
            return True

        def read(target, kind, flags, out):
            self.assertEqual((target, kind, flags), (credentials.TARGET, 1, 0))
            data = held["data"]
            blob = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
            item = credentials.Credential(CredentialBlobSize=len(data), CredentialBlob=blob)
            held["buffer"] = (blob, item)
            ctypes.cast(out, ctypes.POINTER(credentials.CredPtr))[0] = ctypes.pointer(item)
            return True

        api.CredReadW.side_effect = read
        api.CredWriteW.side_effect = write
        with patch.dict(os.environ, {"NVIDIA_API_KEY": ""}), patch.object(sys, "platform", "win32"), patch.object(credentials, "_vault", return_value=api):
            credentials.save_key("  synthetic-dummy  ")
            self.assertEqual(credentials.get_key(), "synthetic-dummy")
            api.CredFree.assert_called_once()
            credentials.clear_key()
            api.CredDeleteW.assert_called_once_with(credentials.TARGET, 1, 0)


if __name__ == "__main__":
    unittest.main()
