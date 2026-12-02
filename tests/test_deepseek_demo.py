"""Offline regression checks for the isolated demo; never call a model service."""
import io
import json
import ssl
import unittest
from http.client import RemoteDisconnected
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError

from tools import deepseek_demo_decisions as demo


class DemoTests(unittest.TestCase):
    def observation(self, posture="upright", greeted=True, space_clear=True, captured=10):
        return demo.Observation(posture, greeted, space_clear, captured)

    def decide(self, observation=None, content='{"action":"wave"}', clock=lambda: 11):
        return demo.decide(observation or self.observation(), lambda _: content, 5, clock)

    def response(self, content='{"action":"wave"}', finish="stop"):
        result = io.BytesIO(json.dumps({"choices": [{
            "finish_reason": finish, "message": {"content": content},
        }]}).encode())
        result.status = 200
        return result

    def test_four_demo_cases(self):
        with patch("builtins.print"):
            self.assertEqual(demo.run_cases(demo.fixture_model, False, 5), 0)

    def test_local_gate_never_calls_model(self):
        for obs in (self.observation(space_clear=False), self.observation(greeted=False),
                    self.observation(posture="recovering")):
            model = Mock(side_effect=AssertionError("must not call"))
            self.assertEqual(demo.decide(obs, model, 5, lambda: 11), ("hold", "local_gate"))
            model.assert_not_called()

    def test_invalid_or_expired_observation_never_calls_model(self):
        for captured, age in ((0, 5), (12, 5), (float("nan"), 5),
                              (float("inf"), 5), (None, 5), ("10", 5),
                              (10, float("inf")), (10, float("nan")), (10, 0)):
            with self.subTest(captured=captured, age=age):
                model = Mock()
                self.assertEqual(demo.decide(self.observation(captured=captured), model,
                                             age, lambda: 11), ("hold", "stale_observation"))
                model.assert_not_called()

    def test_result_expires_while_model_runs(self):
        self.assertEqual(self.decide(clock=iter([11, 16]).__next__),
                         ("hold", "stale_decision"))

    def test_action_must_match_state(self):
        self.assertEqual(self.decide(content='{"action":"stand"}'),
                         ("hold", "action_not_allowed_for_state"))
        self.assertEqual(self.decide(self.observation(posture="seated")),
                         ("hold", "action_not_allowed_for_state"))

    def test_malformed_content_falls_back(self):
        for content in (None, "not json", "[]", "null", '{"action":"attack"}',
                        '{"action":true}', '{"action":"wave","extra":1}',
                        "[" * 2000 + "]" * 2000):
            with self.subTest(content=str(content)[:40]):
                self.assertEqual(self.decide(content=content)[0], "hold")

    def test_http_error_is_closed(self):
        body = io.BytesIO(b"error")
        model = Mock(side_effect=HTTPError(demo.ENDPOINT, 429, "limited", {}, body))
        self.assertEqual(demo.decide(self.observation(), model, 5, lambda: 11),
                         ("hold", "http_429"))
        self.assertTrue(body.closed)

    def test_transport_failures_fall_back(self):
        for error in (TimeoutError(), URLError("offline"), RemoteDisconnected()):
            self.assertEqual(demo.decide(self.observation(), Mock(side_effect=error),
                                         5, lambda: 11)[0], "hold")

    @patch.object(demo.time, "monotonic", return_value=11)
    def test_default_transport_does_not_retry_ambiguous_eof(self, _clock):
        error = URLError(ssl.SSLEOFError("EOF after POST may have been sent"))
        with patch.object(demo, "urlopen", side_effect=error) as send:
            with self.assertRaises(URLError):
                demo.deepseek_decision(self.observation(), "test-key")
            self.assertEqual(send.call_count, 1)

    @patch.object(demo.time, "monotonic", return_value=11)
    def test_direct_retries_only_handshake_eof(self, _clock):
        connection = Mock(sock=None)
        def connect():
            if connection.connect.call_count == 1:
                raise ssl.SSLEOFError("handshake failed")
            connection.sock = Mock()
        connection.connect.side_effect = connect
        connection.getresponse.return_value = self.response()
        result = demo.deepseek_decision(self.observation(), "test-key", connection=connection)
        self.assertEqual(demo.parse_action(result), "wave")
        self.assertEqual(connection.connect.call_count, 2)
        connection.request.assert_called_once()

    @patch.object(demo.time, "monotonic", return_value=11)
    def test_direct_does_not_retry_after_post(self, _clock):
        for error in (ssl.SSLEOFError("response EOF"), RemoteDisconnected()):
            connection = Mock()
            connection.getresponse.side_effect = error
            with self.assertRaises(type(error)):
                demo.deepseek_decision(self.observation(), "test-key", connection=connection)
            connection.request.assert_called_once()
            connection.close.assert_called_once()

    @patch.object(demo.time, "monotonic", return_value=11)
    def test_response_size_is_bounded_and_closed(self, _clock):
        response = io.BytesIO(b" " * (demo.MAX_RESPONSE_BYTES + 2))
        response.status = 200
        with patch.object(demo, "urlopen", return_value=response):
            with self.assertRaisesRegex(ValueError, "size limit"):
                demo.deepseek_decision(self.observation(), "test-key")
        self.assertTrue(response.closed)

    @patch.object(demo.time, "monotonic", return_value=11)
    def test_incomplete_or_malformed_envelope_falls_back(self, _clock):
        responses = [self.response(finish="length")]
        for envelope in ({}, {"choices": []}, {"choices": None}):
            response = io.BytesIO(json.dumps(envelope).encode())
            response.status = 200
            responses.append(response)
        for response in responses:
            with patch.object(demo, "urlopen", return_value=response):
                result = demo.decide(self.observation(),
                                     lambda obs: demo.deepseek_decision(obs, "test-key"),
                                     5, lambda: 11)
                self.assertEqual(result[0], "hold")
                self.assertTrue(response.closed)


if __name__ == "__main__":
    unittest.main()
