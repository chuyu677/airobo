"""Cross-module acceptance: real local TCP/HTTP, fake camera detector and actuators."""
import contextlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
from pathlib import Path
import socket
import subprocess
import sys
import queue
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np
from agent.live import make_model, run
from agent.analyze_log import summarize
from motion.onboard_daemon import OnboardMotionDaemon
from transport.protocol import JsonlSocket
from vision.apriltag_target import AprilTagTarget
from vision.runtime import LatestVision, SimulatedVision, apriltag_vision


class FakeLink:
    def __init__(self): self.sent = []
    def send(self, message): self.sent.append(message)
    def close(self): pass


def request(obs, intent='attack', rid='test'):
    return dict(v=1, type='request', session=obs['session'], frame_id=obs['frame_id'],
                max_age_ms=200, id=rid, intent=intent)


class FullChainTests(unittest.TestCase):
    def daemon(self, **kwargs):
        return OnboardMotionDaemon(host='127.0.0.1', port=0, sim=True,
                                   require_imu=False, request_interval_s=.01, **kwargs)

    def test_cancelled_queued_request_never_runs_after_recovery(self):
        executed = []
        d = self.daemon(vision=SimulatedVision(), action_executor=lambda n, t, e: (executed.append(n), True)[1])
        enter, release = threading.Event(), threading.Event()
        original = d._run_request_worker
        def delayed(*args):
            enter.set()
            release.wait(2)
            original(*args)
        d._run_request_worker = delayed
        link = FakeLink()
        d._active_link = link
        d._dispatch_request(request(d.record_local_observation(), 'approach'), link)
        self.assertTrue(enter.wait(1))
        try:
            for n in range(5): d.handle_imu_sample(0, 0, -9.8, at_ms=10+n*20)
        finally:
            release.set()
        d._active_worker.join(1)
        self.assertEqual(executed, ['stand_up_back', 'stand'])
        self.assertEqual([m['status'] for m in link.sent if m['type'] == 'ack'], ['accepted', 'interrupted'])
        self.assertTrue(d._active_token.cancelled.is_set())

    def test_acceptance_order_is_atomic_with_fall(self):
        d = self.daemon(vision=SimulatedVision(), action_executor=lambda *args: True)
        entered, release = threading.Event(), threading.Event()
        class PausedLink(FakeLink):
            def send(self, message):
                if message.get('status') == 'accepted':
                    entered.set(); release.wait(2)
                super().send(message)
        link = PausedLink(); d._active_link = link
        # Hold the player so the request cannot finish before the fall.
        d._player_lock.acquire()
        dispatch = threading.Thread(target=d._dispatch_request, args=(request(d.record_local_observation()), link))
        dispatch.start(); self.assertTrue(entered.wait(1))
        def fall():
            for n in range(5): d.handle_imu_sample(0, 0, -9.8, at_ms=10+n*20)
        falling = threading.Thread(target=fall)
        falling.start()
        release.set(); dispatch.join(1)
        deadline = time.monotonic()+1
        while d.arbiter.active_request_id is not None and time.monotonic()<deadline: time.sleep(.005)
        d._player_lock.release(); falling.join(1); d._active_worker.join(1)
        statuses = [m['status'] for m in link.sent if m['type']=='ack']
        self.assertEqual(statuses, ['accepted','interrupted'])

    def test_accepted_but_delayed_worker_cannot_execute_expired_frame(self):
        executed=[]
        d=self.daemon(vision=SimulatedVision(),action_executor=lambda *args:executed.append(args) or True)
        entered,release=threading.Event(),threading.Event()
        original=d._run_request_worker
        def delayed(*args):
            entered.set();release.wait(2);original(*args)
        d._run_request_worker=delayed
        link=FakeLink();d._dispatch_request(request(d.record_local_observation()),link)
        self.assertTrue(entered.wait(1))
        d.advance_sim_clock(1000)
        release.set();d._active_worker.join(1)
        self.assertEqual(executed,[])
        self.assertEqual([m['status'] for m in link.sent if m['type']=='ack'],['accepted','interrupted'])

    def test_malformed_client_does_not_kill_listener(self):
        d = self.daemon()
        try:
            port = d.start()
            for invalid in (b'{"v":1,"type":[]}\n', b'{"v":1,"type":{}}\n', b'{bad}\n'):
                with socket.create_connection(('127.0.0.1',port), timeout=1) as sock:
                    sock.recv(4096); sock.sendall(invalid)
                    try: sock.recv(4096)
                    except OSError: pass
                link = JsonlSocket(socket.create_connection(('127.0.0.1',port)), timeout=1)
                self.assertEqual(link.recv()['type'], 'observation')
                link.close()
            self.assertTrue(d._srv_thread.is_alive())
        finally: d.stop()

    def test_disconnect_reconnect_and_incremental_logs(self):
        calls = []
        def execute(name, times, event):
            calls.append(name)
            if len(calls)==2: d._active_link.close()
            return not event.is_set()
        d = self.daemon(action_executor=execute)
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp)/'session.jsonl'
            stop = threading.Event(); timer = threading.Timer(5, stop.set); timer.start()
            try:
                port = d.start()
                with contextlib.redirect_stdout(io.StringIO()):
                    rows = run('127.0.0.1',port,samples=4,stop=stop,reconnect=True,
                               reconnect_delay_s=.02,interval_s=.02,connection_timeout_s=.5,log_path=log)
                saved=[json.loads(line) for line in log.read_text(encoding='utf-8').splitlines()]
                self.assertEqual(len(rows),4)
                self.assertGreaterEqual(len({r['session'] for r in rows}),2)
                self.assertTrue(any(r.get('event')=='disconnected' for r in saved))
                self.assertEqual(sum('status' in r for r in saved),4)
                self.assertEqual(summarize(saved)['rounds'],4)
            finally: timer.cancel(); d.stop()

    def test_log_is_flushed_even_when_caller_interrupts(self):
        d=self.daemon()
        with tempfile.TemporaryDirectory() as tmp:
            log=Path(tmp)/'log.jsonl'
            try:
                port=d.start()
                with patch('agent.live.print',side_effect=RuntimeError('caller stopped')):
                    with self.assertRaises(RuntimeError): run('127.0.0.1',port,log_path=log)
                rows=[json.loads(line) for line in log.read_text().splitlines()]
                self.assertTrue(any(r.get('status')=='completed' for r in rows))
            finally: d.stop()

    def test_session_rotation_bounds_history_without_replay(self):
        d=self.daemon()
        try:
            port=d.start()
            with contextlib.redirect_stdout(io.StringIO()):
                rows=run('127.0.0.1',port,samples=520,interval_s=.01)
            self.assertEqual(len(rows),256)
            self.assertEqual(len({r['session'] for r in rows}),2)
            self.assertLessEqual(len(d.arbiter._frames),128)
            self.assertLessEqual(len(d.arbiter._seen_requests),512)
            self.assertLessEqual(len(d.executed_log),256)
        finally: d.stop()

    def test_default_sim_produces_imu_and_completes_actions(self):
        d=OnboardMotionDaemon(host='127.0.0.1',port=0,sim=True,vision=SimulatedVision())
        try:
            port=d.start()
            with contextlib.redirect_stdout(io.StringIO()): rows=run('127.0.0.1',port,samples=20,interval_s=.05)
            self.assertTrue(any(r['status']=='rejected' for r in rows))
            self.assertTrue(any(r['intent']=='attack' and r['status']=='completed' for r in rows))
        finally: d.stop()

    def test_stale_apriltag_rejected_at_robot_even_with_recent_wire_frame(self):
        visual=LatestVision(lambda _:dict(visible=True,offset_px=0,distance_m=.2),lambda:None)
        visual.process(None)
        d=self.daemon(vision=visual)
        obs=d.record_local_observation()
        visual.process(None,time.monotonic()-2)
        link=FakeLink(); d._dispatch_request(request(obs),link)
        self.assertEqual(link.sent[0]['reason'],'target_unavailable_or_unsafe')
        self.assertIsNone(d.arbiter.active_request_id)

    def test_apriltag_config_requires_measured_parameters(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'tag.json'; p.write_text('{}')
            with self.assertRaises(ValueError): apriltag_vision(p)

    def test_rejected_visual_request_stays_rejected_after_target_returns(self):
        visual=LatestVision(lambda _:dict(visible=True,offset_px=0,distance_m=.2),lambda:None)
        d=self.daemon(vision=visual)
        req=request(d.record_local_observation())
        link=FakeLink();d._dispatch_request(req,link)
        self.assertEqual(link.sent[0]['status'],'rejected')
        visual.process(None)
        d._dispatch_request(req,link)
        acks=[m for m in link.sent if m['type']=='ack']
        self.assertTrue(acks[-1]['duplicate'])
        self.assertEqual(acks[-1]['status'],'rejected')
        self.assertIsNone(d.arbiter.active_request_id)

    def test_calibration_resolution_and_distortion_are_applied(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'calibration.npz'
            np.savez(path,mtx_array=np.array([[100,0,32],[0,100,24],[0,0,1]]),dist_array=np.array([.1,0,0,0,0]))
            fake=SimpleNamespace(detect=lambda _:[])
            detector=AprilTagTarget(path,.05,tag_id=7,detector=fake,image_size=(64,48))
            with self.assertRaises(ValueError): detector(np.zeros((10,10,3),np.uint8))
            undistort=lambda image,*args:image
            with patch.dict(sys.modules,{'cv2':SimpleNamespace(undistort=undistort)}):
                self.assertFalse(detector(np.zeros((48,64,3),np.uint8))['visible'])

    def test_documented_cli_pair_completes_without_injected_test_hooks(self):
        with tempfile.TemporaryDirectory() as tmp:
            log=Path(tmp)/'cli.jsonl'
            server=subprocess.Popen([sys.executable,'-u','-m','motion.onboard_daemon',
                '--sim','--sim-target','--host','127.0.0.1','--port','0'],
                stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
            lines=queue.Queue()
            threading.Thread(target=lambda:lines.put(server.stdout.readline()),daemon=True).start()
            try:
                first=lines.get(timeout=8)
                port=int(first.split('127.0.0.1:')[1].split()[0])
                client=subprocess.run([sys.executable,'-m','agent.live','--host','127.0.0.1',
                    '--port',str(port),'--samples','20','--log',str(log)],
                    capture_output=True,text=True,timeout=12)
                self.assertEqual(client.returncode,0,client.stderr)
                saved=[json.loads(line) for line in log.read_text(encoding='utf-8').splitlines()]
                self.assertEqual(summarize(saved)['rounds'],20)
                self.assertTrue(any(r.get('intent')=='attack' and r.get('status')=='completed' for r in saved))
            finally:
                server.terminate()
                try: server.communicate(timeout=5)
                except subprocess.TimeoutExpired:
                    server.kill();server.communicate(timeout=5)

    def test_apriltag_to_both_model_apis_to_robot_execution(self):
        # Detector geometry is mocked; camera pipeline, pose conversion, HTTP clients,
        # asynchronous decisions, TCP protocol, arbitration and action dispatch are real.
        class Detector:
            def detect(self,image):
                return [SimpleNamespace(tag_id=7,decision_margin=50,center=(31.5,20))]
            def detection_pose(self,*args,**kwargs):
                pose=np.eye(4);pose[2,3]=.2
                return pose,0,0
        class Source:
            def read(self): return True,np.zeros((48,64,3),dtype=np.uint8)
            def close(self): pass
        for provider in ('qwen','openai'):
            with self.subTest(provider=provider), tempfile.TemporaryDirectory() as tmp:
                calibration=Path(tmp)/'camera.npz';np.savez(calibration,mtx_array=np.array([[100,0,31.5],[0,100,23.5],[0,0,1]]))
                detector=AprilTagTarget(calibration,.05,tag_id=7,detector=Detector())
                visual=LatestVision(detector,Source)
                payloads=[]
                class Handler(BaseHTTPRequestHandler):
                    def do_POST(self):
                        payloads.append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
                        time.sleep(.12)
                        body=({'choices':[{'message':{'content':'{"intent":"attack"}'}}]} if provider=='qwen'
                              else {'output':[{'content':[{'text':'{"intent":"attack"}'}]}]})
                        data=json.dumps(body).encode();self.send_response(200);self.end_headers();self.wfile.write(data)
                    def log_message(self,*args): pass
                http=ThreadingHTTPServer(('127.0.0.1',0),Handler)
                threading.Thread(target=http.serve_forever,daemon=True).start()
                d=self.daemon(vision=visual)
                try:
                    port=d.start()
                    with patch.dict('os.environ',{'TEST_MODEL_KEY':'fake'}):
                        model=make_model(provider,'test-model',f'http://127.0.0.1:{http.server_port}',
                                         'TEST_MODEL_KEY',timeout_s=1,interval_s=.02)
                        with contextlib.redirect_stdout(io.StringIO()):
                            rows=run('127.0.0.1',port,model=model,samples=20,interval_s=.03)
                    self.assertTrue(payloads)
                    self.assertTrue(any(r['intent']=='attack' and r['status']=='completed' for r in rows))
                    self.assertIn(('combat_upright_shove',1),d.executed_log)
                    self.assertEqual(visual.snapshot()['target']['tag_id'],7)
                finally:
                    d.stop();http.shutdown();http.server_close()


if __name__=='__main__': unittest.main()
