"""Single-owner real camera capture with bounded snapshot HTTP preview.

No opponent detection. Image receipt times are not exposure timestamps.
"""
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from vision.runtime import CameraSource, unknown_target


class CameraPreview:
    def __init__(self, device=0, host='127.0.0.1', port=8081):
        self.device, self.host, self.port = device, host, port
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.received = self.first = None
        self.sequence = 0
        self.jpeg = None
        self.shape = None
        self.error = None
        self.worker = self.http_thread = self.server = None

    def start(self):
        owner = self
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                with owner.lock:
                    fresh = owner.received is not None and time.monotonic()-owner.received < .5
                    jpeg = owner.jpeg if fresh else None
                if jpeg is None:
                    self.send_error(503, 'Camera frame unavailable or stale')
                    return
                self.send_response(200)
                self.send_header('Content-Type', 'image/jpeg')
                self.send_header('Content-Length', str(len(jpeg)))
                self.send_header('Cache-Control', 'no-store')
                self.end_headers()
                try: self.wfile.write(jpeg)
                except (BrokenPipeError, ConnectionResetError): pass
            def log_message(self, *args): pass
        self.server = ThreadingHTTPServer((self.host, self.port), Handler)
        self.port = self.server.server_port
        self.http_thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.http_thread.start()
        self.worker = threading.Thread(target=self._capture, daemon=True)
        self.worker.start()

    def _capture(self):
        import cv2
        source = None
        try:
            source = CameraSource(self.device)
            while not self.stop_event.is_set():
                ok, frame = source.read()
                received = time.monotonic()
                if not ok: raise OSError('camera read failed')
                ok, encoded = cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, 80])
                if not ok: raise OSError('jpeg encode failed')
                with self.lock:
                    self.first = received if self.first is None else self.first
                    self.received, self.jpeg = received, encoded.tobytes()
                    self.sequence += 1
                    self.shape = list(frame.shape)
                    self.error = None
        except Exception as exc:
            with self.lock: self.error = str(exc)
        finally:
            if source is not None: source.close()

    def snapshot(self):
        with self.lock:
            age = time.monotonic()-self.received if self.received else None
            fresh = age is not None and age < .5 and self.error is None
            fps = (self.sequence-1)/(self.received-self.first) if self.sequence > 1 else None
            return dict(target=unknown_target(), vision_status='detector_not_configured',
                        camera=dict(valid=fresh, frame_id=self.sequence, age_ms=age*1000 if age is not None else None,
                                    shape=self.shape, receive_fps=fps, error=self.error,
                                    preview_path='/', preview_port=self.port,
                                    timestamp_kind='robot_frame_receipt'))

    def close(self):
        self.stop_event.set()
        if self.server:
            self.server.shutdown()
            self.server.server_close()
        if self.worker: self.worker.join(2)
        if self.http_thread: self.http_thread.join(2)
