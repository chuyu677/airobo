import asyncio
import json
import math
import struct
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

from agent.arena import relative_xy
from agent.policy import choose
from motion.balance import Balance, Profile, Reading, attitude, frames
from motion.sources import Demo, LatestIMU
from transport.robot import Robot, encode
from tools.calibrate_rest import estimate


class BodyTests(unittest.TestCase):
    def setUp(self):
        self.commands = []
        self.b = Balance(Profile(gains={1: [2, 0]}),
                         lambda span, joints: self.commands.append((span, joints)))

    def tick(self, ms, pitch=0, roll=0, **kwargs):
        p, r = math.radians(pitch), math.radians(roll)
        now = ms/1000
        return self.b.tick(Reading(now, (math.cos(p)*math.cos(r), math.cos(p)*math.sin(r),
                                         math.sin(p)), **kwargs), now)

    def test_fusion_uses_centered_recent_head_and_view(self):
        view = {"head": (1.,985,1444), "camera": (1.,8.)}
        got = self.tick(1000, **view)
        self.assertTrue(got["vision_used"])
        self.assertAlmostEqual(got["roll_deg"], 1.6)
        view["head"] = (1.,985,1600)
        self.assertFalse(self.tick(1010, **view)["vision_used"])
        view["head"] = (1.,985,1444)
        self.assertFalse(self.tick(1300, **view)["vision_used"])
        self.assertIsNone(attitude(Reading(1,(0,0,0)),1,Profile()))

    def test_servo_feedback_and_bounded_correction(self):
        status = self.tick(0, joints={1:(0, self.b.stand[1]+80)})
        self.assertEqual(status["angle_feedback_axes"], ["pitch"])
        self.assertEqual(self.b.state,"balancing")
        self.tick(200, pitch=30)
        self.assertEqual(self.commands[-1][1][1], self.b.stand[1]+35)
        self.tick(400)
        self.assertEqual(self.commands[-1][1], self.b.stand)

    def test_both_getups_match_complete_vendor_sequence(self):
        for side, tilt in (("front",90),("back",-90)):
            with self.subTest(side=side):
                self.setUp()
                for ms in range(0, 600, 20):
                    self.tick(ms, pitch=tilt)
                self.assertEqual(self.b.state,"getting_up")
                for ms in range(600, 8001, 20):
                    self.tick(ms)
                self.assertEqual(self.commands,frames("stand_up_"+side))
                self.assertEqual(self.b.state,"ready")

    def test_uncalibrated_feedback_counteracts_measured_displacement(self):
        servo = 2
        goal = self.b.stand[servo]
        self.tick(1000, pitch=14, joints={servo:(1., goal+40)})
        self.assertEqual(self.commands[-1][1][servo],goal-10)
        self.tick(1200)
        self.assertEqual(self.commands[-1][1][servo],goal)

    def test_failed_recovery_latches(self):
        for ms in range(0, 12000, 20):
            self.tick(ms, pitch=89)
        self.assertEqual(self.b.state, "needs_assistance")
        self.assertEqual(len(self.commands),len(frames("stand_up_front")))

    def test_missing_imu_mid_motion(self):
        for ms in range(0, 700, 20):
            self.tick(ms,pitch=89)
        count = len(self.commands)
        self.b.tick(None, .96)
        self.assertEqual(self.b.state,"needs_assistance")
        self.assertEqual(len(self.commands),count)

    def test_short_impact_and_side_fall(self):
        self.assertEqual(Balance(Profile(), lambda *_: None).tick(None, 0)["angle_feedback_axes"], [])
        self.tick(0, pitch=85)
        self.tick(200)
        for ms in range(400,1800,20):
            self.tick(ms, roll=85)
        self.assertFalse(self.commands)

    def test_serial_timestamp_and_invalid_packet_during_getup(self):
        imu = LatestIMU()
        flat = struct.pack("<6f",0,0,1,0,0,0)
        imu.receive(flat)
        stamp, accel = imu.sample
        self.assertIsNone(attitude(Reading(stamp,accel),stamp+.21,Profile()))
        for ms in range(0,700,20):
            self.tick(ms,pitch=90)
        sent = len(self.commands)
        for packet in [struct.pack("<6f",math.nan,0,1,0,0,0), bytes(24), b"x"]:
            imu.receive(flat)
            imu.receive(packet)
            self.assertIsNone(imu.sample)
            result = self.b.tick(None,.71)
            self.assertEqual(result["fault"],"imu_unavailable")
        self.assertEqual(len(self.commands),sent)

    def test_calibrated_mount_and_rest_profile(self):
        rows = [{"observation":{"mode":"hardware-monitor", "session":"bench", "seq":n,
                 "capture_s":n/20, "imu_age_ms":0, "acceleration":[-9.8,0,0],
                 "head_pulses":[981,1440], "camera_roll_deg":2.5}} for n in range(25)]
        profile = Profile(**estimate(rows, {}))
        self.assertEqual((profile.gravity,profile.upright_x_sign,profile.camera_zero), (9.8,-1,2.5))
        self.assertIsNone(attitude(Reading(1,(9.8,0,0)),1,profile))
        repeated = [{"observation": dict(row["observation"], imu_received_s=0.)} for row in rows]
        with self.assertRaises(ValueError):
            estimate(repeated, {})
        rows[-1]["observation"]["acceleration"] = [0,0,9.8]
        with self.assertRaises(ValueError):
            estimate(rows, {})


class WireTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.robot = Robot(Demo(),Profile(),"demo")
        self.control = asyncio.create_task(self.robot.control())
        self.server = await asyncio.start_server(self.robot.serve, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        self.reader, self.writer = await asyncio.open_connection("127.0.0.1", self.port)

    async def asyncTearDown(self):
        self.writer.close()
        await self.writer.wait_closed()
        self.server.close()
        await self.server.wait_closed()
        self.control.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await self.control

    async def msg(self, **fields):
        self.writer.write(encode(dict(v=1, **fields)))
        await self.writer.drain()
        return json.loads(await self.reader.readline())

    async def test_idempotency_expiry_and_scope(self):
        obs = await self.msg(type="poll")
        req = dict(type="request", seq=obs["seq"], id=1, session=obs["session"],intent="observe")
        ack = await self.msg(**req)
        self.assertEqual(ack["status"], "accepted")
        self.assertEqual(await self.msg(**req),ack)
        req.update(id=2,intent="arbitrary")
        self.assertEqual((await self.msg(**req))["reason"], "unknown_intent")
        await asyncio.sleep(.35)
        req.update(id=3,intent="steady")
        self.assertEqual((await self.msg(**req))["reason"], "expired")

    async def test_reconnect_rejects_old_session(self):
        first = await self.msg(type="poll")
        self.writer.close()
        await self.writer.wait_closed()
        self.reader,self.writer = await asyncio.open_connection("127.0.0.1",self.port)
        second = await self.msg(type="poll")
        self.assertNotEqual(first["session"],second["session"])
        self.writer.write(encode(dict(v=1,type="request",session=first["session"],id=1,
                                      seq=first["seq"],intent="steady")))
        await self.writer.drain()
        self.assertEqual(await self.reader.readline(),b"")

    async def test_local_recovery_has_priority(self):
        self.robot.source.start -= 4
        await asyncio.sleep(.06)
        obs = await self.msg(type="poll")
        self.assertEqual(obs["state"], "front")
        ack = await self.msg(type="request", session=obs["session"], seq=obs["seq"],
                             id=1, intent="steady")
        self.assertEqual(ack["reason"], "local_control")


class ViewTests(unittest.TestCase):
    def test_view_angle_and_no_edges(self):
        import numpy as np
        from vision.body_view import edge_roll
        y,x=np.indices((120,160))
        # Smooth parallel stripes with a known image-plane slope.
        gray=110+100*np.sin((y-.15*x)*.20)
        self.assertAlmostEqual(edge_roll(gray), math.degrees(math.atan(.15)), delta=1)
        self.assertIsNone(edge_roll(np.zeros_like(gray)))

    def test_relative_to_body_axes(self):
        poses={"self":{"x_mm":10,"y_mm":20,"yaw_deg":90},
               "peer":{"x_mm":110,"y_mm":70,"yaw_deg":0}}
        self.assertEqual(relative_xy(poses),(50,-100))
        self.assertIsNone(relative_xy({}))


class ModelTests(unittest.TestCase):
    def test_local_provider_contract(self):
        replies = iter(["steady","something_else"])
        sent = []
        class Endpoint(BaseHTTPRequestHandler):
            def do_POST(self):
                sent.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                answer = json.dumps({"message":{"content":json.dumps({"intent":next(replies)})}})
                self.send_response(200)
                self.end_headers()
                self.wfile.write(answer.encode())
            def log_message(self,*args):
                pass
        with HTTPServer(("127.0.0.1",0),Endpoint) as server:
            worker = threading.Thread(target=server.serve_forever,daemon=True)
            worker.start()
            obs = dict(mode="demo", state="ready", pitch_deg=0,roll_deg=0,
                       joint_error_pulse=0,vision_used=False)
            url=f"http://127.0.0.1:{server.server_port}/api/chat"
            try:
                self.assertEqual(choose(obs, None, "test", url),"steady")
                with self.assertRaises(ValueError):
                    choose(obs, None, "test",url)
            finally:
                server.shutdown()
                worker.join()
        self.assertEqual(json.loads(sent[0]["messages"][1]["content"])["state"],"ready")


if __name__ == "__main__":
    unittest.main()
