"""Regression cases from the three PR reviews; no hardware or cloud calls."""
import socket
import subprocess
import sys
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from agent.decision import DecisionAdapter, MatchState
from agent.model_qwen import AsyncDecisionCache
from motion.combat_arbiter import MotionArbiter
from motion.onboard_daemon import OnboardMotionDaemon
from transport.loopback import RobotEndpoint, receive, send, serve
from transport.protocol import JsonlSocket


class IntegrationTests(unittest.TestCase):
    def summary(self, **changes):
        s = dict(session='s', frame_id=1, self_state='ready', boundary='unknown',
                 target_visible=True, target_offset_px=-100, target_distance_m=.2,
                 pending_action=None)
        return dict(s, **changes)

    def test_invalid_model_and_nonfinite_distance_hold(self):
        s = MatchState()
        s.update(dict(v=1, type='observation', session='s', frame_id=1, state='ready',
                      target=dict(visible=True, offset_px=0, distance_m=float('nan'))))
        for value in ({}, [], 'attack'):
            self.assertEqual(DecisionAdapter(lambda _: value).decide(s), 'hold')

    def test_cache_expires_from_inference_start(self):
        c = AsyncDecisionCache(lambda _: 'attack', max_cache_age_s=1)
        with patch('agent.model_qwen.time.monotonic', return_value=10):
            c._run_background(self.summary(), 's', c._generation, 0)
        self.assertIsNone(c.diagnostics['cached_intent'])

    def test_cache_invalidates_inflight_and_completed_on_state_change(self):
        release = threading.Event()
        c = AsyncDecisionCache(lambda _: (release.wait(2), 'turn_left')[1], min_interval_s=100)
        self.assertEqual(c(self.summary()), 'hold')
        self.assertEqual(c(self.summary(frame_id=2, target_visible=False)), 'hold')
        release.set()
        deadline = time.monotonic() + 2
        while c.diagnostics['in_flight'] and time.monotonic() < deadline:
            time.sleep(.005)
        self.assertFalse(c.diagnostics['in_flight'])
        self.assertEqual(c(self.summary(frame_id=3)), 'hold')
        c._cached_intent = 'turn_left'
        c._cached_session = 's'
        c._cached_at = time.monotonic()
        self.assertEqual(c(self.summary(frame_id=4, target_offset_px=100)), 'hold')
        self.assertEqual(c(self.summary(frame_id=5)), 'hold')

    def test_invalid_cache_result_releases_worker(self):
        c = AsyncDecisionCache(lambda _: {})
        c._in_flight = True
        c._run_background(self.summary(), 's', 0, time.monotonic())
        self.assertFalse(c.diagnostics['in_flight'])
        self.assertIsNotNone(c.diagnostics['last_error'])

    def test_robot_rejects_attack_while_recovering(self):
        calls = []
        r = RobotEndpoint(calls.append)
        o = r.observe(state='recovering')
        result = r.handle(dict(v=1, type='request', session=o['session'], id='r',
                               frame_id=o['frame_id'], max_age_ms=200, intent='attack'))
        self.assertEqual(result[0]['status'], 'rejected')
        self.assertFalse(calls)

    def test_default_loopback_emits_second_observation(self):
        ready, ports = threading.Event(), []
        threading.Thread(target=serve, kwargs=dict(port=0, ready=ready, bound_port=ports), daemon=True).start()
        self.assertTrue(ready.wait(2))
        with socket.create_connection(('127.0.0.1', ports[0]), timeout=2) as sock:
            with sock.makefile('rwb') as stream:
                o = receive(stream)
                send(stream, dict(v=1, type='request', session=o['session'], id='r',
                                  frame_id=o['frame_id'], max_age_ms=200, intent='hold'))
                self.assertEqual(receive(stream)['status'], 'accepted')
                self.assertEqual(receive(stream)['status'], 'completed')
                self.assertGreater(receive(stream)['frame_id'], o['frame_id'])

    def test_live_waits_for_action_longer_than_connection_timeout(self):
        source = '''
import sys, threading, time
sys.path[:0] = ['agent', 'transport']
from live import run
from loopback import RobotEndpoint, serve
ready, ports = threading.Event(), []
endpoint = RobotEndpoint(executor=lambda _: time.sleep(3.1))
threading.Thread(target=serve, kwargs=dict(port=0, endpoint=endpoint, ready=ready,
    bound_port=ports, observations=[dict(state='ready')]), daemon=True).start()
assert ready.wait(2)
assert run('127.0.0.1', ports[0], action_timeout_s=5)[0]['status'] == 'completed'
'''
        result = subprocess.run([sys.executable, '-c', source], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_sideways_and_inverted_do_not_become_ready(self):
        for accel in ((.1, 9.8, 0), (-9.8, 0, 0)):
            a = MotionArbiter()
            for t in (0, 300, 650):
                a.update_imu(*accel, t)
            self.assertEqual(a.current_state(650), 'recovering')

    def test_busy_until_actual_completion(self):
        a = MotionArbiter(require_imu=False)
        for t in (0, 10000):
            a.record_observation(t, t)
            ack, _ = a.evaluate_request(dict(id=str(t), session='demo', frame_id=t,
                                             max_age_ms=200, intent='hold'), t)
        self.assertEqual(ack['reason'], 'action_busy')

    def test_exact_action_file_playback_and_frame_cancellation(self):
        d = OnboardMotionDaemon(sim=True, require_imu=False)
        d.sim = False
        calls = []
        event = threading.Event()
        def write(seconds, positions):
            calls.append((seconds, positions))
            event.set()
        d._board = SimpleNamespace(bus_servo_set_position=write)
        self.assertFalse(d._default_execute('combat_upright_shove', 1, event))
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(calls[0][1]), 18)
        event.clear()
        d._board = SimpleNamespace(bus_servo_set_position=lambda *args: calls.append(args))
        self.assertTrue(d._default_execute('stand', 1, event))
        self.assertFalse(d._default_execute('missing', 1, event))

    def test_daemon_generates_own_frames_and_continues(self):
        d = OnboardMotionDaemon(host='127.0.0.1', port=0, sim=True, require_imu=False)
        try:
            port = d.start()
            link = JsonlSocket(socket.create_connection(('127.0.0.1', port)), timeout=2)
            try:
                o = link.recv()
                link.send(dict(v=1, type='request', session=o['session'], id='r',
                               frame_id=o['frame_id'], max_age_ms=200, intent='hold'))
                self.assertEqual(link.recv()['status'], 'accepted')
                self.assertEqual(link.recv()['status'], 'completed')
                self.assertGreater(link.recv()['frame_id'], o['frame_id'])
            finally:
                link.close()
        finally:
            d.stop()

    def test_stale_sensor_prevents_frame_output(self):
        d = OnboardMotionDaemon(sim=True, require_imu=True)
        d.sim = False
        d._imu = SimpleNamespace(sample=(time.monotonic() - 2, (9.8, 0, 0)))
        calls = []
        d._board = SimpleNamespace(bus_servo_set_position=lambda *args: calls.append(args))
        self.assertFalse(d._default_execute('stand', 1, threading.Event()))
        self.assertEqual(calls, [])
        d._imu.sample = (time.monotonic(), (1000, 0, 0))
        self.assertFalse(d._default_execute('stand', 1, threading.Event()))
        self.assertEqual(calls, [])


if __name__ == '__main__':
    unittest.main()
