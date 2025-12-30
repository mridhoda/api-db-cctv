"""
Enhanced API Server - Backend untuk Dashboard React
Menggabungkan streaming CCTV + detection dengan WebSocket real-time updates
"""

import argparse
import atexit
import io
import logging
import queue
import sys
from flask import Flask, Response, jsonify, send_from_directory, request
from flask import Flask, Response, jsonify, send_from_directory, request
# Removed eventlet patching for stability on Windows with OpenCV
# import eventlet
# eventlet.monkey_patch()

from flask_cors import CORS

from flask_cors import CORS
from flask_socketio import SocketIO, emit
import cv2
import time
import threading
import json
import os
from pathlib import Path
from datetime import datetime
from collections import deque
import numpy as np
import gspread
from oauth2client.service_account import ServiceAccountCredentials

app = Flask(__name__)
CORS(app)
socketio = SocketIO(app, cors_allowed_origins="*", async_mode='threading')

CONFIG_PATH = Path(__file__).parent / "control_panel_config.json"
DEMO_CONFIG_PATH = Path(__file__).parent / "demo_config.json"

# Google Sheets configuration
SHEETS_SCOPE = ['https://spreadsheets.google.com/feeds', 'https://www.googleapis.com/auth/drive']
sheets_client = None
worksheet = None
sheets_connected = False
sheets_lock = threading.Lock()

# Web App URL (alternative to gspread)
# Set via environment or config file
WEBAPP_URL = os.getenv('WEBAPP_URL', '')  # Will be loaded from config

class _QueueWriter(io.TextIOBase):
    def __init__(self, message_queue, fallback_stream):
        super().__init__()
        self._queue = message_queue
        self._fallback = fallback_stream
        self._buffer = ""

    def write(self, s):
        if not s:
            return 0
        self._buffer += str(s)
        while "\n" in self._buffer:
            line, self._buffer = self._buffer.split("\n", 1)
            line = line.rstrip("\r")
            if line:
                try:
                    self._queue.put_nowait(line)
                except Exception:
                    try:
                        self._fallback.write(line + "\n")
                        self._fallback.flush()
                    except Exception:
                        pass
        return len(s)

    def flush(self):
        if self._buffer:
            line = self._buffer.rstrip("\r\n")
            self._buffer = ""
            if line:
                try:
                    self._queue.put_nowait(line)
                except Exception:
                    pass
        try:
            self._fallback.flush()
        except Exception:
            pass

    @property
    def encoding(self):
        return getattr(self._fallback, "encoding", "utf-8")

    def isatty(self):
        return getattr(self._fallback, "isatty", lambda: False)()


class _ConsoleTui:
    def __init__(self, stream, original_stdout):
        self.stream = stream
        self._original_stdout = original_stdout
        self._queue = queue.Queue(maxsize=2000)
        self._logs = deque(maxlen=120)
        self._stop = threading.Event()

        self._console = None
        self._layout = None
        self._rich_available = False

    @property
    def message_queue(self):
        return self._queue

    def start(self):
        try:
            from rich.console import Console
            from rich.layout import Layout
            from rich.live import Live
            from rich.panel import Panel
            from rich.table import Table
            from rich.text import Text
        except Exception:
            return False

        self._rich_available = True
        self._console = Console(file=self._original_stdout, force_terminal=True)

        def render():
            stats = dict(self.stream.stats or {})
            try:
                last_update = self.stream.sheets_data_cache.get("last_update", 0) or 0
            except Exception:
                last_update = 0
            age = int(time.time() - last_update) if last_update else None

            status_table = Table.grid(expand=True)
            status_table.add_column(ratio=1)
            status_table.add_column(ratio=1)
            status_table.add_row("Stream", str(self.stream.connection_status))
            status_table.add_row("Running", "Yes" if self.stream.running else "No")
            status_table.add_row("Detection", "On" if self.stream.detection_enabled else "Off")
            status_table.add_row("JPEG Q", str(self.stream.jpeg_quality))
            status_table.add_row("Frame Skip", str(self.stream.frame_skip))

            stats_table = Table.grid(expand=True)
            stats_table.add_column(ratio=1)
            stats_table.add_column(ratio=1)
            inbound = stats.get("inbound", 0)
            outbound = stats.get("outbound", 0)
            try:
                sheets_cache = self.stream.sheets_data_cache or {}
                if sheets_cache.get("last_update"):
                    inbound = sheets_cache.get("loading_count", inbound)
                    outbound = sheets_cache.get("rehab_count", outbound)
            except Exception:
                pass

            stats_table.add_row("Inbound", str(inbound))
            stats_table.add_row("Outbound", str(outbound))
            stats_table.add_row("Trucks", str(stats.get("trucks", 0)))

            sheets_table = Table.grid(expand=True)
            sheets_table.add_column(ratio=1)
            sheets_table.add_column(ratio=1)
            sheets_table.add_row("Mode", "WebApp" if WEBAPP_URL else "gspread")
            sheets_table.add_row("Connected", "Yes" if sheets_connected else "No")
            sheets_table.add_row("Last Update", f"{age}s ago" if age is not None else "N/A")
            try:
                sheets_table.add_row("Latest Plate", str(self.stream.sheets_data_cache.get("latest_plate", "N/A")))
            except Exception:
                sheets_table.add_row("Latest Plate", "N/A")

            header = Text("CCTV API Server (TUI)", style="bold")
            header.append("  |  API: http://localhost:5001  |  WS: ws://localhost:5001")
            header.append("  |  Ctrl+C to stop")

            top = Table.grid(expand=True)
            top.add_column(ratio=1)
            top.add_column(ratio=1)
            top.add_column(ratio=1)
            top.add_row(
                Panel(status_table, title="Status", border_style="cyan"),
                Panel(stats_table, title="Stats", border_style="green"),
                Panel(sheets_table, title="Sheets", border_style="magenta"),
            )

            logs_text = "\n".join(list(self._logs)[-40:]) if self._logs else ""
            logs_panel = Panel(Text(logs_text), title="Logs", border_style="yellow")

            layout = Layout()
            layout.split_column(
                Layout(Panel(header), size=3),
                Layout(top, size=11),
                Layout(logs_panel, ratio=1),
            )
            return layout

        def loop():
            from rich.live import Live

            with Live(render(), console=self._console, refresh_per_second=6, screen=True) as live:
                while not self._stop.is_set():
                    drained = 0
                    while drained < 200:
                        try:
                            line = self._queue.get_nowait()
                        except queue.Empty:
                            break
                        self._logs.append(line)
                        drained += 1
                    live.update(render(), refresh=True)
                    time.sleep(0.1)

        threading.Thread(target=loop, daemon=True).start()
        return True

    def stop(self):
        self._stop.set()


class _QueueLogHandler(logging.Handler):
    def __init__(self, message_queue):
        super().__init__()
        self._queue = message_queue

    def emit(self, record):
        try:
            msg = self.format(record)
            if msg:
                self._queue.put_nowait(msg)
        except Exception:
            pass


def _maybe_enable_tui(stream):
    original_stdout = sys.stdout
    original_stderr = sys.stderr
    tui = _ConsoleTui(stream=stream, original_stdout=original_stdout)

    if not tui.start():
        return None

    sys.stdout = _QueueWriter(tui.message_queue, original_stdout)
    sys.stderr = _QueueWriter(tui.message_queue, original_stderr)

    handler = _QueueLogHandler(tui.message_queue)
    handler.setFormatter(logging.Formatter("[%(levelname)s] %(name)s: %(message)s"))
    root_logger = logging.getLogger()
    root_logger.addHandler(handler)
    root_logger.setLevel(logging.INFO)
    logging.getLogger("werkzeug").setLevel(logging.INFO)

    try:
        tui.message_queue.put_nowait("TUI enabled. Logs will appear below.")
    except Exception:
        pass

    def cleanup():
        try:
            tui.stop()
            root_logger.removeHandler(handler)
        finally:
            sys.stdout = original_stdout
            sys.stderr = original_stderr

    atexit.register(cleanup)
    return tui


class EnhancedCCTVStream:
    def __init__(self):
        self.cap = None
        self.frame = None
        self.detection_frame = None
        self.running = False
        self.lock = threading.Lock()
        self.rtsp_url = None
        self.last_frame_time = time.time()
        self.connection_status = "Disconnected"
        
        # Optimization settings
        self.frame_skip = 2
        self.jpeg_quality = 65
        self.detection_enabled = True
        
        # Stats tracking
        self.stats = {
            'inbound': 0,
            'outbound': 0,
            'trucks': 0,
            'capacity': 84,
            'fps': 0,
            'latency': 0
        }
        
        # Activity logs (keep last 50)
        self.activity_logs = deque(maxlen=50)
        
        # Detection data for overlay
        self.detections = []
        self.detection_lock = threading.Lock()
        
        # FPS calculation
        self.frame_times = deque(maxlen=30)
        
        # Google Sheets data cache
        self.sheets_data_cache = {
            'last_update': 0,
            'loading_count': 0,
            'rehab_count': 0,
            'latest_plate': 'N/A',
            'latest_loading': 0,
            'latest_rehab': 0,
            'latest_driver': 'Unknown',
            'latest_items': 'Unknown'
        }
        
    def load_config(self):
        """Load RTSP URL from config (prefer demo_config.json then control_panel_config.json)"""
        try:
            # Try demo_config.json first (Unified Test / Demo mode)
            if DEMO_CONFIG_PATH.exists():
                with open(DEMO_CONFIG_PATH, 'r') as f:
                    config = json.load(f)
                    cameras = config.get("cameras", [])
                    if cameras:
                        # Use first camera source
                        self.rtsp_url = cameras[0].get("source", "")
                        print(f"✓ Loaded Stream URL from DEMO config: {self.rtsp_url}")
                        return True

            if CONFIG_PATH.exists():
                with open(CONFIG_PATH, 'r') as f:
                    config = json.load(f)
                    profiles = config.get("profiles", {})
                    last_profile = config.get("last_profile", "")
                    
                    if last_profile and last_profile in profiles:
                        self.rtsp_url = profiles[last_profile]["source"]
                        print(f"✓ Loaded RTSP URL from profile: {last_profile}")
                        return True
        except Exception as e:
            print(f"Error loading config: {e}")
        return False
    
    def connect(self, rtsp_url=None):
        """Connect to RTSP stream with optimized settings"""
        if rtsp_url:
            self.rtsp_url = rtsp_url
        elif not self.rtsp_url:
            self.load_config()
        
        if not self.rtsp_url:
            print("No RTSP URL configured")
            return False
        
        print(f"Connecting to RTSP stream...")
        self.connection_status = "Connecting..."
        socketio.emit('status_update', {'status': 'Connecting...'})
        
        try:
            os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = (
                "rtsp_transport;tcp|"
                "max_delay;0|"
                "fflags;nobuffer|"
                "flags;low_delay"
            )
            
            self.cap = cv2.VideoCapture(self.rtsp_url, cv2.CAP_FFMPEG)
            
            if self.cap.isOpened():
                self.cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            
            start_time = time.time()
            while time.time() - start_time < 10:
                if self.cap.isOpened():
                    ret, test_frame = self.cap.read()
                    if ret and test_frame is not None:
                        self.connection_status = "Connected"
                        print("✓ RTSP connected successfully!")
                        socketio.emit('status_update', {'status': 'Connected'})
                        return True
                time.sleep(0.5)
            
            self.connection_status = "Connection Failed"
            socketio.emit('status_update', {'status': 'Connection Failed'})
            return False
        except Exception as e:
            print(f"Error connecting to RTSP: {e}")
            self.connection_status = f"Error: {e}"
            socketio.emit('status_update', {'status': f'Error: {e}'})
            return False
    
    def start(self):
        """Start streaming thread (non-blocking, uses real thread for OpenCV)"""
        self.running = True
        threading.Thread(target=self._capture_loop, daemon=True).start()
        return True
    
    def _capture_loop(self):
        """Capture frames from RTSP - Optimized for low latency"""
        frame_count = 0
        consecutive_failures = 0
        
        while self.running:
            if not self.cap or not self.cap.isOpened():
                if self.connection_status != "Connecting...":
                    print("Connection lost or not established, attempting to connect...")
                    self.connection_status = "Connecting..."
                    socketio.emit('status_update', {'status': 'Connecting...'})
                
                # Try to connect
                if self.connect():
                    consecutive_failures = 0
                else:
                    time.sleep(2) # Wait before retry
                    continue
            
            # Frame skipping for low latency
            
            # Frame skipping for low latency
            for _ in range(self.frame_skip):
                self.cap.grab()
            
            ret, frame = self.cap.retrieve()
            
            if ret and frame is not None:
                frame_count += 1
                current_time = time.time()
                
                # Calculate FPS
                self.frame_times.append(current_time)
                if len(self.frame_times) >= 2:
                    duration = self.frame_times[-1] - self.frame_times[0]
                    if duration > 0:
                        fps = len(self.frame_times) / duration
                        self.stats['fps'] = round(fps, 1)
                
                # Calculate latency
                self.stats['latency'] = round((current_time - self.last_frame_time) * 1000)
                
                if frame_count % self.frame_skip == 0:
                    with self.lock:
                        self.frame = frame.copy()
                        self.last_frame_time = current_time
                        
                        # Apply detection overlay if enabled
                        if self.detection_enabled:
                            self.detection_frame = self._apply_detection_overlay(frame.copy())
                        else:
                            self.detection_frame = frame.copy()
                
                consecutive_failures = 0
                self.connection_status = "Connected"
                
                # Emit stats every 30 frames
                if frame_count % 30 == 0:
                    socketio.emit('stats_update', self.stats)
            else:
                consecutive_failures += 1
                if consecutive_failures % 10 == 0:
                    print(f"Failed to read frame (failures: {consecutive_failures})")
                
                # Force reconnect if too many failures (approx 2.5 seconds)
                if consecutive_failures > 50:
                    print("⚠️ Too many read failures, forcing reconnection...")
                    if self.cap:
                        self.cap.release()
                    self.connection_status = "Disconnected"
                    socketio.emit('status_update', {'status': 'Reconnecting...'})
                
                time.sleep(0.05)
    
    def _apply_detection_overlay(self, frame):
        """Apply detection bounding boxes to frame"""
        with self.detection_lock:
            for det in self.detections:
                x1, y1, x2, y2 = det['bbox']
                label = det['label']
                confidence = det['confidence']
                color = det.get('color', (0, 255, 0))
                
                # Draw bounding box
                cv2.rectangle(frame, (int(x1), int(y1)), (int(x2), int(y2)), color, 2)
                
                # Draw label background
                label_text = f"{label}: {confidence:.0%}"
                (label_w, label_h), _ = cv2.getTextSize(label_text, cv2.FONT_HERSHEY_SIMPLEX, 0.6, 2)
                cv2.rectangle(frame, (int(x1), int(y1) - label_h - 10), 
                            (int(x1) + label_w, int(y1)), color, -1)
                
                # Draw label text
                cv2.putText(frame, label_text, (int(x1), int(y1) - 5),
                           cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 2)
        
        return frame
    
    def get_frame(self, with_detection=True):
        """Get current frame as JPEG - Optimized for speed"""
        with self.lock:
            source_frame = self.detection_frame if with_detection else self.frame
            
            if source_frame is not None:
                # Resize untuk web
                frame_resized = cv2.resize(source_frame, (960, 540), interpolation=cv2.INTER_LINEAR)
                
                # Encode to JPEG
                encode_params = [
                    cv2.IMWRITE_JPEG_QUALITY, self.jpeg_quality,
                    cv2.IMWRITE_JPEG_OPTIMIZE, 0,
                    cv2.IMWRITE_JPEG_PROGRESSIVE, 0
                ]
                ret, jpeg = cv2.imencode('.jpg', frame_resized, encode_params)
                if ret:
                    return jpeg.tobytes()
        return None
    
    def add_activity_log(self, log_type, item, count, driver, plate, status='verified'):
        """Add new activity log and broadcast via WebSocket"""
        log = {
            'id': int(time.time() * 1000),
            'time': datetime.now().strftime('%H:%M'),
            'type': log_type,
            'item': item,
            'count': count,
            'driver': driver,
            'plate': plate,
            'status': status,
            'timestamp': datetime.now().isoformat()
        }
        
        self.activity_logs.appendleft(log)
        
        # Update stats only when sheets are not the source of truth
        if not sheets_connected:
            if log_type == 'inbound':
                self.stats['inbound'] += count
            elif log_type == 'outbound':
                self.stats['outbound'] += count
        
        # Broadcast to all connected clients
        socketio.emit('new_activity', log)
        socketio.emit('stats_update', self.stats)
        
        return log
    
    def update_detections(self, detections):
        """Update detection data for overlay"""
        with self.detection_lock:
            self.detections = detections
    
    def stop(self):
        """Stop streaming"""
        self.running = False
        if self.cap:
            self.cap.release()
        self.connection_status = "Disconnected"
        socketio.emit('status_update', {'status': 'Disconnected'})

# Global stream instance
stream = EnhancedCCTVStream()

# ==================== GOOGLE SHEETS INTEGRATION ====================

def connect_google_sheets():
    """Connect to Google Sheets"""
    global sheets_client, worksheet
    
    try:
        # Load config
        if not CONFIG_PATH.exists():
            print("Config file not found")
            return False
            
        with open(CONFIG_PATH, 'r') as f:
            config = json.load(f)
            
        profiles = config.get("profiles", {})
        last_profile = config.get("last_profile", "")
        
        if not last_profile or last_profile not in profiles:
            print("No valid profile found")
            return False
            
        profile = profiles[last_profile]
        creds_path = profile.get("creds")
        sheet_id = profile.get("sheet_id")
        worksheet_name = profile.get("worksheet", "AUTO_ID")
        
        if not creds_path or not sheet_id:
            print("Missing credentials or sheet_id in config")
            return False
            
        if not os.path.exists(creds_path):
            print(f"Credentials file not found: {creds_path}")
            return False
        
        print("Connecting to Google Sheets...")
        creds = ServiceAccountCredentials.from_json_keyfile_name(creds_path, SHEETS_SCOPE)
        sheets_client = gspread.authorize(creds)
        
        sheet = sheets_client.open_by_key(sheet_id)
        worksheet = sheet.worksheet(worksheet_name)
        
        print(f"Google Sheets connected! Worksheet: {worksheet_name}")
        return True
        
    except Exception as e:
        print(f"Error connecting to Google Sheets: {e}")
        return False

def fetch_sheets_data():
    """Fetch latest data from Google Sheets (via Web App or gspread)"""
    global worksheet, WEBAPP_URL
    
    # Try Web App first (if configured)
    if WEBAPP_URL:
        return fetch_from_webapp()
    
    # Fallback to gspread
    if not worksheet:
        return None
    
    try:
        with sheets_lock:
            # Get all records
            records = worksheet.get_all_records()
            
            if not records:
                return None
            
            def _parse_number(value):
                if isinstance(value, (int, float)):
                    return float(value)
                text = str(value).strip()
                if not text:
                    return None
                text = text.replace(",", ".")
                try:
                    return float(text)
                except ValueError:
                    return None

            def _sum_or_count(key):
                total = 0.0
                nonempty_count = 0
                has_numeric = False
                for row in records:
                    value = row.get(key)
                    if value is None:
                        continue
                    number = _parse_number(value)
                    if number is None:
                        text = str(value).strip()
                        if text:
                            nonempty_count += 1
                    else:
                        has_numeric = True
                        total += number
                if has_numeric:
                    return int(total) if total.is_integer() else total
                return nonempty_count

            # Loading = Barang Masuk, Rehab = Barang Keluar
            loading_count = _sum_or_count('Loading')
            rehab_count = _sum_or_count('Rehab')
            
            # Get latest entry (last row with Plat)
            latest_plate = 'N/A'
            jam_datang = ''
            jam_selesai = ''
            
            # Loop from bottom to find last entry with Plat data
            for i in range(len(records) - 1, -1, -1):
                record = records[i]
                plat = record.get('Plat', '')
                if plat and str(plat).strip():
                    latest_plate = str(plat).strip()
                    jam_datang = str(record.get('Jam Datang', ''))
                    jam_selesai = str(record.get('Jam Selesai', ''))
                    break
            
            return {
                'loading_count': loading_count,
                'rehab_count': rehab_count,
                'latest_plate': latest_plate,
                'jam_datang': jam_datang,
                'jam_selesai': jam_selesai,
                'total_records': len(records)
            }
            
    except Exception as e:
        print(f"Error fetching sheets data: {e}")
        import traceback
        traceback.print_exc()
        return None

def fetch_from_webapp():
    """Fetch data from Google Apps Script Web App"""
    global WEBAPP_URL
    
    try:
        import requests
        
        print(f"Fetching data from Web App: {WEBAPP_URL}")
        response = requests.get(WEBAPP_URL, timeout=10)
        
        if response.status_code != 200:
            print(f"Web App returned status: {response.status_code}")
            return None
        
        data = response.json()
        
        if data.get('status') != 'success':
            print(f"Web App error: {data.get('message', 'Unknown error')}")
            return None
        
        # Extract data from Web App response
        webapp_data = data.get('data', {})
        
        return {
            'loading_count': webapp_data.get('loading_count', 0),
            'rehab_count': webapp_data.get('rehab_count', 0),
            'latest_plate': webapp_data.get('latest_plate', 'N/A'),
            'latest_loading': webapp_data.get('latest_loading', 0),
            'latest_rehab': webapp_data.get('latest_rehab', 0),
            'jam_datang': webapp_data.get('jam_datang', ''),
            'jam_selesai': webapp_data.get('jam_selesai', ''),
            'total_records': webapp_data.get('total_records', 0),
            'tanggal': webapp_data.get('tanggal', ''),
            'kloter': webapp_data.get('kloter', '')
        }
        
    except Exception as e:
        print(f"Error fetching from Web App: {e}")
        return None

def sheets_update_loop():
    """Background thread to fetch sheets data periodically"""
    global stream
    global sheets_connected
    
    while True:
        try:
            data = fetch_sheets_data()
            
            if data:
                sheets_connected = True
                # Update stream stats
                stream.stats['inbound'] = data['loading_count']
                stream.stats['outbound'] = data['rehab_count']
                
                # Update loading truck data
                stream.sheets_data_cache = {
                    'last_update': time.time(),
                    'loading_count': data['loading_count'],
                    'rehab_count': data['rehab_count'],
                    'latest_plate': data['latest_plate'],
                    'latest_loading': data.get('latest_loading', 0),
                    'latest_rehab': data.get('latest_rehab', 0),
                    'latest_driver': 'Driver',  # Could parse from sheet if available
                    'latest_items': 'Items'  # Could parse from sheet if available
                }
                
                # Broadcast updates
                socketio.emit('stats_update', stream.stats)
                socketio.emit('sheets_update', stream.sheets_data_cache)
                
        except Exception as e:
            print(f"Error in sheets update loop: {e}")
        
        # Update every 5 seconds
        time.sleep(5)

# Global stream instance
# stream = EnhancedCCTVStream()  # Already declared above

def generate_frames(with_detection=True):
    """Generator untuk streaming MJPEG"""
    # Create empty frame for loading state
    empty_frame = np.zeros((480, 640, 3), dtype=np.uint8)
    cv2.putText(empty_frame, "Loading / Reconnecting...", (160, 240), 
                cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
    _, encoded_empty = cv2.imencode('.jpg', empty_frame)
    empty_bytes = encoded_empty.tobytes()
    
    # Always yield at least one frame to prevent WSGI "write before start_response" error
    yield (b'--frame\r\n'
           b'Content-Type: image/jpeg\r\n\r\n' + empty_bytes + b'\r\n')

    while True:
        try:
            frame = stream.get_frame(with_detection=with_detection)
            if frame:
                yield (b'--frame\r\n'
                       b'Content-Type: image/jpeg\r\n\r\n' + frame + b'\r\n')
            else:
                # If no frame available yet, yield keeping-alive or empty frame slowly
                pass
            time.sleep(0.04) # Limit loop speed
        except Exception as e:
            print(f"Error in generate_frames: {e}")
            time.sleep(1)

# ==================== REST API ROUTES ====================

@app.route('/api/stream/video')
def video_feed():
    """Video streaming route with detection overlay"""
    return Response(generate_frames(with_detection=True),
                    mimetype='multipart/x-mixed-replace; boundary=frame')

@app.route('/api/stream/video_raw')
def video_feed_raw():
    """Raw video streaming route without detection overlay"""
    return Response(generate_frames(with_detection=False),
                    mimetype='multipart/x-mixed-replace; boundary=frame')

@app.route('/api/status')
def get_status():
    """Get stream status"""
    return jsonify({
        'status': stream.connection_status,
        'running': stream.running,
        'last_frame': time.time() - stream.last_frame_time if stream.frame is not None else None,
        'fps': stream.stats.get('fps', 0),
        'latency': stream.stats.get('latency', 0)
    })

@app.route('/api/stats')
def get_stats():
    """Get warehouse stats"""
    return jsonify(stream.stats)

@app.route('/api/activities')
def get_activities():
    """Get activity logs"""
    return jsonify(list(stream.activity_logs))

@app.route('/api/stream/start')
def start_stream():
    """Start streaming"""
    if stream.start():
        return jsonify({'status': 'success', 'message': 'Streaming started'})
    return jsonify({'status': 'error', 'message': 'Failed to start stream'}), 500

@app.route('/api/stream/stop')
def stop_stream():
    """Stop streaming"""
    stream.stop()
    return jsonify({'status': 'success', 'message': 'Streaming stopped'})

@app.route('/api/settings')
def get_settings():
    """Get current settings"""
    return jsonify({
        'frame_skip': stream.frame_skip,
        'jpeg_quality': stream.jpeg_quality,
        'detection_enabled': stream.detection_enabled
    })

@app.route('/api/settings/quality/<int:quality>')
def set_quality(quality):
    """Set JPEG quality (30-95)"""
    if 30 <= quality <= 95:
        stream.jpeg_quality = quality
        return jsonify({'status': 'success', 'quality': quality})
    return jsonify({'status': 'error', 'message': 'Quality must be between 30-95'}), 400

@app.route('/api/settings/frameskip/<int:skip>')
def set_frame_skip(skip):
    """Set frame skip (1-5)"""
    if 1 <= skip <= 5:
        stream.frame_skip = skip
        return jsonify({'status': 'success', 'frame_skip': skip})
    return jsonify({'status': 'error', 'message': 'Frame skip must be between 1-5'}), 400

@app.route('/api/settings/detection/<int:enabled>')
def set_detection(enabled):
    """Enable/disable detection overlay (0 or 1)"""
    stream.detection_enabled = bool(enabled)
    return jsonify({'status': 'success', 'detection_enabled': stream.detection_enabled})

# Test endpoint untuk simulasi activity log
@app.route('/api/test/activity/<log_type>')
def test_activity(log_type):
    """Test endpoint to simulate activity log"""
    import random
    
    drivers = ['Budi Santoso', 'Asep Supriatna', 'Joko Anwar', 'Siti Nurhaliza', 'Ahmad Dhani']
    items = ['Elektronik Box A', 'Furniture Set', 'Raw Material', 'Finished Goods', 'Spare Parts']
    plates = ['B 9283 UKL', 'D 8821 XZ', 'B 1234 ABC', 'F 5678 DEF', 'L 9012 GHI']
    
    log = stream.add_activity_log(
        log_type=log_type,
        item=random.choice(items),
        count=random.randint(1, 50),
        driver=random.choice(drivers),
        plate=random.choice(plates),
        status='verified'
    )
    
    return jsonify(log)

# ==================== GOOGLE SHEETS API ROUTES ====================

@app.route('/api/sheets/status')
def sheets_status():
    """Get Google Sheets connection status"""
    connected = worksheet is not None
    return jsonify({
        'connected': connected,
        'last_update': stream.sheets_data_cache.get('last_update', 0),
        'data': stream.sheets_data_cache if connected else None
    })

@app.route('/api/sheets/refresh')
def sheets_refresh():
    """Manually refresh sheets data"""
    data = fetch_sheets_data()
    if data:
        stream.stats['inbound'] = data['loading_count']
        stream.stats['outbound'] = data['rehab_count']
        
        stream.sheets_data_cache = {
            'last_update': time.time(),
            'loading_count': data['loading_count'],
            'rehab_count': data['rehab_count'],
            'latest_plate': data['latest_plate'],
            'latest_loading': data.get('latest_loading', 0),
            'latest_rehab': data.get('latest_rehab', 0),
            'latest_driver': 'Driver',
            'latest_items': 'Items'
        }
        
        socketio.emit('stats_update', stream.stats)
        socketio.emit('sheets_update', stream.sheets_data_cache)
        
        return jsonify({'status': 'success', 'data': data})
    else:
        return jsonify({'status': 'error', 'message': 'Failed to fetch data'}), 500

@app.route('/api/sheets/reconnect')
def sheets_reconnect():
    """Reconnect to Google Sheets"""
    if connect_google_sheets():
        return jsonify({'status': 'success', 'message': 'Reconnected to Google Sheets'})
    else:
        return jsonify({'status': 'error', 'message': 'Failed to connect'}), 500

@app.route('/api/sheets/webhook', methods=['POST'])
def sheets_webhook():
    """Webhook endpoint untuk menerima push dari Google Apps Script"""
    try:
        data = request.get_json()
        
        if not data:
            return jsonify({'status': 'error', 'message': 'No data provided'}), 400
        
        print(f"Webhook received from Apps Script: {data}")
        
        # Update stream stats
        if 'loading_count' in data:
            stream.stats['inbound'] = data['loading_count']
        if 'rehab_count' in data:
            stream.stats['outbound'] = data['rehab_count']
        
        # Update loading truck data
        stream.sheets_data_cache = {
            'last_update': time.time(),
            'loading_count': data.get('loading_count', 0),
            'rehab_count': data.get('rehab_count', 0),
            'latest_plate': data.get('latest_plate', 'N/A'),
            'latest_loading': data.get('latest_loading', 0),
            'latest_rehab': data.get('latest_rehab', 0),
            'latest_driver': 'Driver',
            'latest_items': 'Items',
            'jam_datang': data.get('jam_datang', ''),
            'jam_selesai': data.get('jam_selesai', '')
        }
        
        # Broadcast to all connected clients
        socketio.emit('stats_update', stream.stats)
        socketio.emit('sheets_update', stream.sheets_data_cache)
        
        print(f"Stats updated - Inbound: {stream.stats['inbound']}, Outbound: {stream.stats['outbound']}")
        print(f"Latest plate: {stream.sheets_data_cache['latest_plate']}")
        
        return jsonify({
            'status': 'success',
            'message': 'Data received and broadcasted',
            'data': stream.sheets_data_cache
        })
        
    except Exception as e:
        print(f"Error in webhook: {e}")
        return jsonify({'status': 'error', 'message': str(e)}), 500

# ==================== WEBSOCKET EVENTS ====================

@socketio.on('connect')
def handle_connect(auth=None):
    """Handle client connection"""
    print(f'Client connected: {request.sid}')
    emit('status_update', {'status': stream.connection_status})
    emit('stats_update', stream.stats)
    emit('activities_update', list(stream.activity_logs))

@socketio.on('disconnect')
def handle_disconnect():
    """Handle client disconnection"""
    print(f'Client disconnected: {request.sid}')

@socketio.on('request_stats')
def handle_request_stats():
    """Handle stats request"""
    emit('stats_update', stream.stats)

@socketio.on('request_activities')
def handle_request_activities():
    """Handle activities request"""
    emit('activities_update', list(stream.activity_logs))

# ==================== MAIN ====================

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description="Enhanced API Server (React Dashboard Backend)")
    parser.add_argument(
        "--tui",
        action="store_true",
        help="Show a PowerShell TUI dashboard (requires 'rich').",
    )
    args = parser.parse_args()

    tui = _maybe_enable_tui(stream) if args.tui else None
    if args.tui and tui is None:
        print("TUI requested but 'rich' is not available. Install it with: pip install rich")

    print("=" * 60)
    print("Enhanced API Server - Dashboard React Backend")
    print("=" * 60)
    print()
    
    # Load config and start stream
    if stream.load_config():
        print("Config loaded successfully")
        print("Starting stream...")
        if stream.start():
            print("Stream started successfully!")
        else:
            print("Failed to start stream. You can start it manually from dashboard.")
    else:
        print("No config found. Configure RTSP URL in control panel first.")
    
    # Load Web App URL from config (if exists)
    try:
        if CONFIG_PATH.exists():
            with open(CONFIG_PATH, 'r') as f:
                config = json.load(f)
                # Try to get webapp_url from active profile first
                last_profile = config.get('last_profile', '')
                if last_profile and 'profiles' in config:
                    profile = config['profiles'].get(last_profile, {})
                    WEBAPP_URL = profile.get('webapp_url', '')
                # Fallback to root level
                if not WEBAPP_URL:
                    WEBAPP_URL = config.get('webapp_url', '')
                if WEBAPP_URL:
                    print(f"Web App URL loaded: {WEBAPP_URL[:50]}...")
    except Exception as e:
        print(f"Note: No Web App URL in config: {e}")
    
    # Connect to Google Sheets
    print()
    sheets_connected = False
    
    if WEBAPP_URL:
        print("Using Google Apps Script Web App for data")
        print("Testing Web App connection...")
        test_data = fetch_from_webapp()
        if test_data:
            print("Web App connected successfully!")
            sheets_connected = True
        else:
            print("Failed to connect to Web App. Check URL and deployment.")
    else:
        print("No Web App URL configured. Trying gspread...")
        if connect_google_sheets():
            print("Google Sheets connected successfully (gspread)!")
            sheets_connected = True
        else:
            print("Failed to connect to Google Sheets.")
    
    if sheets_connected:
        # Start background thread for sheets updates
        sheets_thread = threading.Thread(target=sheets_update_loop, daemon=True)
        sheets_thread.start()
        print("Google Sheets live update started!")
    else:
        print("Will run without live data from Google Sheets.")
    
    print()
    print("Server Information:")
    print(f"  - API Endpoint: http://localhost:5001")
    print(f"  - Video Feed: http://localhost:5001/api/stream/video")
    print(f"  - WebSocket: ws://localhost:5001")
    print(f"  - Google Sheets: {'Connected' if worksheet else 'Disconnected'}")
    print()
    print("React Dashboard:")
    print(f"  - Development: http://localhost:5173")
    print(f"  - Configure API URL in dashboard to: http://localhost:5001")
    print()
    print("Press Ctrl+C to stop")
    print("=" * 60)
    
    # Start server with SocketIO
    socketio.run(app, host='0.0.0.0', port=5001, debug=False, allow_unsafe_werkzeug=True)
