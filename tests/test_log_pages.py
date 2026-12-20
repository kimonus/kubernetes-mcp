import json
import unittest
from unittest.mock import Mock, patch

from src import log_pages
from src.server import MAX_OUTPUT, dispatch

ARGS = {"namespace": "allowed", "pod": "pod", "container": "app"}
TIME = "2026-01-01T10:00:00.123456789Z"


class LogPages(unittest.TestCase):
    def setUp(self):
        self.kube = Mock()
        self.data = "".join(f'{TIME} {i} "hello" ' + "Я😀" * 50 + "\n" for i in range(250))
        self.kube.get.return_value = self.data.encode()

    def request(self, name="get_pod_logs", **opts):
        response = dispatch({"jsonrpc": "2.0", "id": 'a"b', "method": "tools/call",
                             "params": {"name": name, "arguments": {**ARGS, **opts}}},
                            self.kube, {"allowed"})
        self.assertLessEqual(len(json.dumps(response).encode()), MAX_OUTPUT)
        result = response["result"]
        if result.get("isError"):
            return None
        return json.loads(result["content"][0]["text"])

    def test_roundtrip_tied_timestamps_and_newest_first(self):
        for name in log_pages.LOG_TOOLS:
            opts = {"tailLines": 300, "sinceSeconds": 90}
            pages = []
            for _ in range(15):
                result = self.request(name, **opts)
                self.assertEqual(result["first_timestamp"], TIME)
                self.assertEqual(result["last_timestamp"], TIME)
                self.assertFalse(result["starts_mid_line"] or result["ends_mid_line"])
                pages.insert(0, result["untrusted_log_text"])
                if not result["continue"]:
                    break
                opts["continue"] = result["continue"]
            self.assertGreater(len(pages), 1)
            self.assertTrue(pages[-1].endswith(self.data.splitlines()[-1] + "\n"))
            self.assertEqual("".join(pages), self.data)
            query = self.kube.get.call_args.args[1]
            self.assertEqual(query["sinceSeconds"], 90)
            self.assertEqual("previous" in query, name == "get_previous_logs")

    def test_append_rotation_scope_and_access(self):
        token = self.request()["continue"]
        opts = {"continue": token}
        self.kube.get.return_value += b"new\n"
        self.assertTrue(self.request(**opts)["available"])
        self.assertTrue(self.request("get_previous_logs", **opts)["stale_cursor"])
        self.assertTrue(self.request(pod="other", **opts)["stale_cursor"])
        self.assertTrue(self.request(sinceSeconds=42, **opts)["stale_cursor"])
        self.kube.get.return_value = b"restarted\n"
        self.assertTrue(self.request(**opts)["stale_cursor"])
        self.kube.reset_mock()
        self.assertIsNone(self.request(namespace="denied", **opts))
        self.kube.get.assert_not_called()

    def test_invalid_args(self):
        for key, value in (("tailLines", 0), ("tailLines", True), ("tailLines", 100001),
                           ("sinceSeconds", 3601), ("sinceSeconds", 1.5),
                           ("continue", None), ("continue", "bogus"), ("offset", 1)):
            self.assertIsNone(self.request(**{key: value}))
        self.kube.get.assert_not_called()

    def test_large_line(self):
        line = TIME + " " + "🔥" * 12000 + "\n"
        self.kube.get.return_value = line.encode()
        pages = []
        opts = {}
        for _ in range(10):
            result = self.request(**opts)
            self.assertEqual(result["ends_mid_line"], bool(pages))
            pages.insert(0, result["untrusted_log_text"])
            if not result["continue"]:
                break
            self.assertTrue(result["starts_mid_line"])
            opts["continue"] = result["continue"]
        self.assertEqual("".join(pages), line)

    def test_clipped_window_and_empty(self):
        self.kube.get.side_effect = [b"a" * 1025, b"latest\n", b""]
        with patch.object(log_pages, "MAX_READ", 1024):
            result = self.request()
            self.assertTrue(result["upstream_clipped"])
            self.assertEqual(result["untrusted_log_text"], "latest\n")
            self.assertEqual(self.kube.get.call_args.args[1]["tailLines"], 1)
            self.assertIsNone(self.request()["continue"])

    def test_sliding_tail(self):
        lines = self.data.encode().splitlines(keepends=True)
        self.kube.get.side_effect = lambda path, query, raw: b"".join(lines[-query["tailLines"]:])
        first = self.request()
        lines.append(b"new entry\n")
        second = self.request(**{"continue": first["continue"]})
        self.assertTrue(second["available"])
        joined = second["untrusted_log_text"] + first["untrusted_log_text"]
        self.assertTrue(self.data.endswith(joined))
        lines.extend([b"newer\n"] * 300)
        self.assertTrue(self.request(**{"continue": first["continue"]})["stale_cursor"])

    def test_identical_prefix_before_tail(self):
        lines = [(TIME + " " + "A" * 400 + str(i) + "\n").encode() for i in range(260)]
        self.kube.get.side_effect = lambda path, query, raw: b"".join(lines[-query["tailLines"]:])
        first = self.request()
        second = self.request(**{"continue": first["continue"]})
        self.assertIsNone(second["continue"])
        joined = second["untrusted_log_text"] + first["untrusted_log_text"]
        self.assertEqual(joined.encode(), b"".join(lines[-200:]))

    def test_exact_limit_uses_sentinel(self):
        self.kube.get.return_value = b"x" * 1024
        with patch.object(log_pages, "MAX_READ", 1024):
            result = self.request()
        self.assertIsNone(result["upstream_clipped"])
        self.assertEqual(result["untrusted_log_text"], "x" * 1024)
        self.assertEqual(self.kube.get.call_args.args[1]["limitBytes"], 1025)

    def test_last_line_fallback_can_continue(self):
        line = b"x" * 70000 + b"\n"
        self.kube.get.side_effect = lambda path, query, raw: line if query["tailLines"] == 1 else b"old\n" * 20000
        with patch.object(log_pages, "MAX_READ", 75000):
            first = self.request()
            second = self.request(**{"continue": first["continue"]})
        self.assertTrue(second["upstream_clipped"])
        self.assertEqual((second["untrusted_log_text"] + first["untrusted_log_text"]).encode(), line)
