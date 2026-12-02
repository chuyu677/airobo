import unittest
from motion.telemetry import canonical_acceleration, measurement
from motion.combat_arbiter import classify_imu_tilt
from motion.onboard_daemon import OnboardMotionDaemon
from transport.protocol import encode_message

class TelemetryTests(unittest.TestCase):
    def test_measured_installation_and_fall_directions(self):
        for raw, expected in [((-.97,0,0),'stable'),((0,0,1),'fallen_front'),((0,0,-1),'fallen_back'),((0,1,0),'unstable')]:
            self.assertEqual(classify_imu_tilt(*canonical_acceleration(raw))[0],expected)
        self.assertEqual(classify_imu_tilt(*canonical_acceleration((float('nan'),0,0)))[0],'unknown')
    def test_missing_and_stale_are_not_positions(self):
        self.assertFalse(measurement(None,10,1)['valid'])
        self.assertIsNone(measurement((8,500),10,1)['value'])
        self.assertIsNone(measurement((10,None),10,1)['value'])
        self.assertFalse(measurement((11,500),10,1)['valid'])
        self.assertEqual(measurement((9.5,500),10,1)['value'],500)
    def test_readonly_blocks_request_and_fall_recovery(self):
        executed=[]
        daemon=OnboardMotionDaemon(sim=True,read_only=True,action_executor=lambda *a:executed.append(a))
        for i in range(8):daemon.handle_imu_sample(0,0,9.8,at_ms=i*100)
        self.assertFalse(executed)
        class Link:
            def __init__(self):self.messages=[]
            def send(self,m):encode_message(m);self.messages.append(m)
        link=Link();daemon._dispatch_request({'id':'x','intent':'attack'},link)
        self.assertEqual(link.messages[0]['reason'],'read_only')
        self.assertTrue(link.messages[1]['read_only'])
        self.assertFalse(daemon._default_execute('stand',1,daemon._stop))
        self.assertFalse(executed)

if __name__=='__main__':unittest.main()
