"""Explicit adapter for this TonyPi's measured negative-X-up, g-unit IMU.

Canonical arbiter acceleration uses m/s², +X upright, +Z prone.
Raw gyro values remain labelled SDK units until calibrated; no heading claim.
"""
import math
import queue
import struct
import threading
import time


def canonical_acceleration(raw):
    if len(raw) != 3 or not all(type(v) in (int, float) and math.isfinite(v) for v in raw):
        return (float('nan'),) * 3
    return (-raw[0] * 9.80665, raw[1] * 9.80665, raw[2] * 9.80665)


def measurement(entry, now, ttl):
    if entry is None:
        return {'value': None, 'valid': False, 'age_ms': None}
    stamp, value = entry
    age = now - stamp
    valid = value is not None and 0 <= age <= ttl
    return {'value': value if valid else None, 'valid': valid, 'age_ms': round(age * 1000, 2)}


class RobotTelemetry:
    def __init__(self):
        from hiwonder.ros_robot_controller_sdk import Board, PacketFunction
        owner = self
        self.sample = self.raw = self.battery = None
        self.joints = {}
        self.head = {}
        self.failures = {}
        self.stop_event = threading.Event()
        self.write_lock = threading.Lock()
        self.data_lock = threading.Lock()
        self.receiver_done = threading.Event()

        class StopReception(BaseException):
            pass

        class SharedBoard(Board):
            def recv_task(self):
                try:
                    super().recv_task()
                except StopReception:
                    pass
                finally:
                    owner.receiver_done.set()

            def packet_report_imu(self, data):
                if len(data) != 24:
                    owner.sample = owner.raw = None
                    return
                values = struct.unpack('<6f', data)
                if not all(math.isfinite(v) for v in values):
                    owner.sample = owner.raw = None
                    return
                stamp = time.monotonic()
                owner.raw = (stamp, values)
                owner.sample = (stamp, canonical_acceleration(values[:3]))

            def packet_report_sys(self, data):
                if len(data) == 3 and data[0] == 4:
                    owner.battery = (time.monotonic(), struct.unpack('<H', data[1:])[0])

            def buf_write(self, func, data):
                with owner.write_lock:
                    super().buf_write(func, data)

        self.functions = PacketFunction
        self.board = SharedBoard()
        original_read = self.board.port.read
        def guarded_read(*args, **kwargs):
            if self.stop_event.is_set(): raise StopReception()
            data = original_read(*args, **kwargs)
            if self.stop_event.is_set(): raise StopReception()
            return data
        self.board.port.read = guarded_read
        self.board.enable_reception()
        self.worker = threading.Thread(target=self._feedback, daemon=True)
        self.worker.start()

    def query(self, servo, command, fmt, pwm=False):
        replies = self.board.pwm_servo_queue if pwm else self.board.bus_servo_queue
        func = self.functions.PACKET_FUNC_PWM_SERVO if pwm else self.functions.PACKET_FUNC_BUS_SERVO
        # Only this worker reads replies; drain stale replies before each request.
        while True:
            try: replies.get_nowait()
            except queue.Empty: break
        self.board.buf_write(func, [command, servo])
        deadline = time.monotonic() + .08
        while not self.stop_event.is_set() and time.monotonic() < deadline:
            try: data = replies.get(timeout=max(.001, deadline-time.monotonic()))
            except queue.Empty: break
            if len(data) == struct.calcsize(fmt):
                fields = struct.unpack(fmt, data)
                if fields[:2] == (servo, command) and (pwm or fields[2] == 0):
                    return fields[-1]
        return None

    def _feedback(self):
        turn = 0
        while not self.stop_event.is_set():
            for servo in range(1, 17):
                if self.stop_event.is_set(): return
                value = self.query(servo, 5, '<BBbh')
                if value is None:
                    self.failures[servo] = self.failures.get(servo, 0) + 1
                    value = self.query(servo, 5, '<BBbh')
                if value is not None and not 0 <= value <= 1000: value = None
                with self.data_lock:
                    self.joints.setdefault(servo, {})['position_pulse'] = (time.monotonic(), value)
            # Spread slow health queries across rounds so positions stay fresh.
            servo = turn % 16 + 1
            for name, cmd, fmt in [('voltage_mv', 7, '<BBbH'), ('temperature_c', 9, '<BBbB')]:
                value = self.query(servo, cmd, fmt)
                with self.data_lock:
                    self.joints.setdefault(servo, {})[name] = (time.monotonic(), value)
            for servo in (1, 2):
                value = self.query(servo, 5, '<BBH', True)
                with self.data_lock: self.head[servo] = (time.monotonic(), value)
            turn += 1
            self.stop_event.wait(.04)

    def snapshot(self):
        now = time.monotonic()
        raw = self.raw
        fresh = raw is not None and 0 <= now-raw[0] <= .5
        xyz = canonical_acceleration(raw[1][:3]) if fresh else None
        pitch = math.degrees(math.atan2(xyz[2], math.hypot(xyz[0], xyz[1]))) if xyz else None
        roll = math.degrees(math.atan2(xyz[1], math.hypot(xyz[0], xyz[2]))) if xyz else None
        with self.data_lock:
            joints = {str(i): {k: measurement(self.joints.get(i, {}).get(k), now, 1 if k == 'position_pulse' else 15)
                      for k in ('position_pulse', 'voltage_mv', 'temperature_c')} for i in range(1, 17)}
            head = {str(i): measurement(self.head.get(i), now, 1) for i in (1, 2)}
        return {'pitch_deg': pitch, 'roll_deg': roll,
                'tilt_deg': math.degrees(math.atan2(math.hypot(xyz[1], xyz[2]), xyz[0])) if xyz else None,
                'imu': {'valid': fresh, 'age_ms': round((now-raw[0])*1000, 2) if raw else None,
                        'acceleration_m_s2': xyz, 'raw_acceleration_g': raw[1][:3] if fresh else None,
                        'gyro_raw_sdk': raw[1][3:] if fresh else None,
                        'axis_profile': 'tonypi_negative_x_up_g'},
                'joints': joints, 'head_pwm': head, 'battery_mv': measurement(self.battery, now, 3),
                'servo_read_retries': dict(self.failures)}

    def close(self):
        self.stop_event.set()
        self.worker.join(2)
        # Cancel the SDK read before closing, preventing its automatic reopen loop.
        self.board.port.cancel_read()
        self.receiver_done.wait(1)
        self.board.enable_reception(False)
        self.board.port.close()
