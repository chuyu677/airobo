"""Offline fixture and Raspberry Pi I/O for the same control loop."""
import logging
import math
import queue
import struct
import threading
import time

from motion.balance import Reading, frames


class LatestIMU:
    """One timestamped packet, replaced by the SDK's serial receive thread."""
    def __init__(self):
        self.sample = None

    def receive(self, payload):
        # The vendor packet contains acceleration then angular velocity (6 floats).
        if len(payload) != 24:
            self.sample = None
            return
        accel = struct.unpack_from("<3f", payload)
        norm = math.hypot(*accel)
        self.sample = (time.monotonic(), accel) if math.isfinite(norm) and norm > 0 else None


class Demo:
    """Scripted sensors, deliberately independent of commands; no physics claims."""
    def __init__(self):
        self.start = time.monotonic()
        self.stand = frames("stand")[0][1]

    def sample(self, now):
        phase = (now-self.start) % 18
        pitch = 14 if 1 <= phase < 2 else 85 if 3 <= phase < 9 else 0
        roll = 10 if 1 <= phase < 2 else 0
        p, r = math.radians(pitch), math.radians(roll)
        return Reading(now, (math.cos(p)*math.cos(r), math.cos(p)*math.sin(r), math.sin(p)),
                       {k: (now, v) for k, v in self.stand.items()},
                       (now, 985, 1444), (now, roll))

    def send(self, seconds, target):
        pass

    def close(self):
        pass


class Hardware:
    def __init__(self, profile, armed, camera):
        from hiwonder.ros_robot_controller_sdk import Board, PacketFunction
        from threading import Lock

        class SharedBoard(Board):
            def __init__(self):
                self.write_lock = Lock()
                self.imu = LatestIMU()
                super().__init__()

            def packet_report_imu(self, data):
                self.imu.receive(data)

            def buf_write(self, func, data):
                with self.write_lock:
                    super().buf_write(func, data)

        self.board = SharedBoard()
        self.board.enable_reception()
        self.functions = PacketFunction
        self.armed = armed
        self.stop = threading.Event()
        self.joints = {}
        self.head = self.camera = None
        self.monitored = sorted(set(profile.gains) | {1, 2, 9, 10})
        self.workers = [threading.Thread(target=self.feedback_loop, daemon=True)]
        if camera is not None:
            self.workers.append(threading.Thread(target=self.camera_loop, args=(camera,), daemon=True))
        for worker in self.workers:
            worker.start()

    def read_pulse(self, servo_id, pwm):
        # Vendor convenience getters wait indefinitely. Match replies by device
        # and command, and bound the wait so a missing servo cannot block others.
        if pwm:
            func, replies, fmt = (self.functions.PACKET_FUNC_PWM_SERVO,
                                  self.board.pwm_servo_queue, "<BBH")
        else:
            func, replies, fmt = (self.functions.PACKET_FUNC_BUS_SERVO,
                                  self.board.bus_servo_queue, "<BBbh")
        self.board.buf_write(func, [0x05, servo_id])
        deadline = time.monotonic() + .05
        while time.monotonic() < deadline:
            try:
                data = replies.get(timeout=max(0, deadline-time.monotonic()))
            except queue.Empty:
                break
            if len(data) == struct.calcsize(fmt):
                fields = struct.unpack(fmt, data)
                if fields[:2] == (servo_id, 5) and (pwm or fields[2] == 0):
                    return fields[-1]
        return None

    def feedback_loop(self):
        try:
            while not self.stop.is_set():
                start = time.monotonic()
                tilt, pan = self.read_pulse(1, True), self.read_pulse(2, True)
                if tilt is not None and pan is not None:
                    self.head = (start, tilt, pan)
                for k in self.monitored:
                    value = self.read_pulse(k, False)
                    if value is not None and 0 <= value <= 1000:
                        self.joints[k] = (time.monotonic(), value)
                self.stop.wait(.04)
        except Exception:
            if not self.stop.is_set():
                logging.exception("Servo feedback stopped")

    def camera_loop(self, index):
        cap = None
        try:
            import cv2
            from vision.body_view import edge_roll
            cap = cv2.VideoCapture(index, cv2.CAP_V4L2)
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            if not cap.isOpened():
                raise OSError("Camera unavailable")
            while not self.stop.is_set():
                ok, image = cap.read()
                if not ok:
                    self.stop.wait(.08)
                    continue
                stamp = time.monotonic()
                driver = cap.get(cv2.CAP_PROP_POS_MSEC)/1000
                if 0 < driver <= stamp and stamp-driver < 10:
                    stamp = driver
                gray = cv2.cvtColor(cv2.resize(image, (160, 120)), cv2.COLOR_BGR2GRAY)
                roll = edge_roll(gray)
                self.camera = None if roll is None else (stamp, roll)
        except Exception:
            logging.exception("Camera unavailable; IMU estimation remains active")
        finally:
            if cap is not None:
                cap.release()

    def sample(self, now):
        imu = self.board.imu.sample
        if imu is None:
            return None
        stamp, accel = imu
        return Reading(stamp, accel, self.joints.copy(), self.head, self.camera)

    def send(self, seconds, target):
        if self.armed:
            self.board.bus_servo_set_position(seconds, list(target.items()))

    def close(self):
        self.stop.set()
        # VideoCapture.release must run on its worker before interpreter teardown.
        # The board must also remain available until outstanding feedback reads end.
        for worker in self.workers:
            worker.join(timeout=1.5)
            if worker.is_alive():
                logging.warning("Still waiting for %s at shutdown", worker.name)
        self.board.enable_reception(False)
        self.board.port.close()
