"""
Streaming Server
Flask + Socket.IO server for video streaming and real-time API
"""

from flask import Flask, Response, jsonify, request, send_from_directory
from flask_cors import CORS
from flask_socketio import SocketIO, emit, join_room, leave_room
import cv2
import numpy as np
import threading
import time
import json
from typing import Dict, Optional, Callable, Any
from collections import defaultdict
import queue


class StreamingServer:
    """
    Web server for streaming video feeds and providing REST API + WebSocket
    """
    
    def __init__(self, host: str = '0.0.0.0', port: int = 8080, config: Optional[Dict] = None):
        """
        Initialize streaming server
        
        Args:
            host: Server host address
            port: Server port
            config: Additional configuration
        """
        self.host = host
        self.port = port
        self.config = config or {}
        
        # Flask app
        self.app = Flask(__name__)
        CORS(self.app)
        self.socketio = SocketIO(self.app, cors_allowed_origins="*", async_mode='threading')
        
        # Camera streams
        self.camera_streams: Dict[str, Any] = {}  # camera_id -> {frame_getter, metadata}
        self.stream_locks: Dict[str, threading.Lock] = defaultdict(threading.Lock)
        
        # Event callbacks
        self.on_start_callback: Optional[Callable] = None
        self.on_stop_callback: Optional[Callable] = None
        self.on_config_update_callback: Optional[Callable] = None
        
        # Stats
        self.clients_count = 0
        self.clients_per_camera: Dict[str, int] = defaultdict(int)
        
        # Running state
        self.running = False
        self.server_thread: Optional[threading.Thread] = None
        
        # Setup routes
        self._setup_routes()
        self._setup_socketio()
        
        print(f"✓ Streaming server initialized on {host}:{port}")
    
    def _setup_routes(self):
        """Setup Flask routes"""
        
        @self.app.route('/')
        def index():
            return jsonify({
                'name': 'CCTV Detection Engine API',
                'version': '1.0.0',
                'status': 'running' if self.running else 'stopped',
                'endpoints': {
                    'health': '/api/health',
                    'cameras': '/api/cameras',
                    'stream': '/stream/<camera_id>',
                    'websocket': '/socket.io'
                }
            })
        
        @self.app.route('/api/health')
        def health():
            return jsonify({
                'status': 'healthy',
                'uptime': time.time() - self.start_time if hasattr(self, 'start_time') else 0,
                'cameras': len(self.camera_streams),
                'clients': self.clients_count
            })
        
        @self.app.route('/api/cameras')
        def get_cameras():
            """Get list of all cameras"""
            cameras = []
            for camera_id, data in self.camera_streams.items():
                cameras.append({
                    'id': camera_id,
                    'name': data.get('name', camera_id),
                    'status': data.get('status', 'unknown'),
                    'viewers': self.clients_per_camera.get(camera_id, 0),
                    'stream_url': f'/stream/{camera_id}'
                })
            return jsonify({'cameras': cameras})
        
        @self.app.route('/api/cameras/<camera_id>')
        def get_camera(camera_id):
            """Get specific camera details"""
            if camera_id not in self.camera_streams:
                return jsonify({'error': 'Camera not found'}), 404
            
            data = self.camera_streams[camera_id]
            return jsonify({
                'id': camera_id,
                'name': data.get('name', camera_id),
                'status': data.get('status', 'unknown'),
                'stats': data.get('stats', {}),
                'viewers': self.clients_per_camera.get(camera_id, 0)
            })
        
        @self.app.route('/api/cameras/<camera_id>/stats')
        def get_camera_stats(camera_id):
            """Get camera statistics"""
            if camera_id not in self.camera_streams:
                return jsonify({'error': 'Camera not found'}), 404
            
            stats = self.camera_streams[camera_id].get('stats', {})
            return jsonify(stats)
        
        @self.app.route('/api/cameras/<camera_id>/start', methods=['POST'])
        def start_camera(camera_id):
            """Start camera detection"""
            if self.on_start_callback:
                try:
                    self.on_start_callback(camera_id)
                    return jsonify({'status': 'success', 'message': f'Camera {camera_id} started'})
                except Exception as e:
                    return jsonify({'status': 'error', 'message': str(e)}), 500
            return jsonify({'status': 'error', 'message': 'Start callback not configured'}), 501
        
        @self.app.route('/api/cameras/<camera_id>/stop', methods=['POST'])
        def stop_camera(camera_id):
            """Stop camera detection"""
            if self.on_stop_callback:
                try:
                    self.on_stop_callback(camera_id)
                    return jsonify({'status': 'success', 'message': f'Camera {camera_id} stopped'})
                except Exception as e:
                    return jsonify({'status': 'error', 'message': str(e)}), 500
            return jsonify({'status': 'error', 'message': 'Stop callback not configured'}), 501
        
        @self.app.route('/api/cameras/<camera_id>/config', methods=['GET', 'PATCH'])
        def camera_config(camera_id):
            """Get or update camera configuration"""
            if request.method == 'GET':
                if camera_id not in self.camera_streams:
                    return jsonify({'error': 'Camera not found'}), 404
                config = self.camera_streams[camera_id].get('config', {})
                return jsonify(config)
            
            elif request.method == 'PATCH':
                if self.on_config_update_callback:
                    try:
                        new_config = request.json
                        self.on_config_update_callback(camera_id, new_config)
                        return jsonify({'status': 'success', 'message': 'Config updated'})
                    except Exception as e:
                        return jsonify({'status': 'error', 'message': str(e)}), 500
                return jsonify({'status': 'error', 'message': 'Config update not supported'}), 501
        
        @self.app.route('/stream/<camera_id>')
        def stream(camera_id):
            """MJPEG video stream endpoint"""
            if camera_id not in self.camera_streams:
                return jsonify({'error': 'Camera not found'}), 404
            
            return Response(
                self._generate_frames(camera_id),
                mimetype='multipart/x-mixed-replace; boundary=frame'
            )
    
    def _setup_socketio(self):
        """Setup Socket.IO event handlers"""
        
        @self.socketio.on('connect')
        def handle_connect():
            self.clients_count += 1
            print(f"Client connected (total: {self.clients_count})")
            emit('connection_response', {'status': 'connected'})
        
        @self.socketio.on('disconnect')
        def handle_disconnect():
            self.clients_count -= 1
            print(f"Client disconnected (total: {self.clients_count})")
        
        @self.socketio.on('subscribe')
        def handle_subscribe(data):
            """Subscribe to camera events"""
            camera_id = data.get('camera_id')
            if camera_id:
                join_room(camera_id)
                self.clients_per_camera[camera_id] += 1
                emit('subscribed', {'camera_id': camera_id})
                print(f"Client subscribed to {camera_id}")
        
        @self.socketio.on('unsubscribe')
        def handle_unsubscribe(data):
            """Unsubscribe from camera events"""
            camera_id = data.get('camera_id')
            if camera_id:
                leave_room(camera_id)
                self.clients_per_camera[camera_id] = max(0, self.clients_per_camera[camera_id] - 1)
                emit('unsubscribed', {'camera_id': camera_id})
                print(f"Client unsubscribed from {camera_id}")
    
    def register_camera(self, camera_id: str, frame_getter: Callable, metadata: Optional[Dict] = None):
        """
        Register a camera stream
        
        Args:
            camera_id: Unique camera identifier
            frame_getter: Callable that returns latest frame (np.ndarray)
            metadata: Optional metadata (name, status, etc.)
        """
        self.camera_streams[camera_id] = {
            'frame_getter': frame_getter,
            'name': metadata.get('name', camera_id) if metadata else camera_id,
            'status': 'registered',
            'stats': {},
            'config': {}
        }
        
        if metadata:
            self.camera_streams[camera_id].update(metadata)
        
        print(f"✓ Camera registered: {camera_id}")
    
    def unregister_camera(self, camera_id: str):
        """Unregister a camera stream"""
        if camera_id in self.camera_streams:
            del self.camera_streams[camera_id]
            print(f"✓ Camera unregistered: {camera_id}")
    
    def update_camera_status(self, camera_id: str, status: str):
        """Update camera connection status"""
        if camera_id in self.camera_streams:
            self.camera_streams[camera_id]['status'] = status
            
            # Broadcast status change via WebSocket
            self.socketio.emit('status', {
                'camera_id': camera_id,
                'status': status
            }, room=camera_id)
    
    def update_camera_stats(self, camera_id: str, stats: Dict):
        """Update camera statistics"""
        if camera_id in self.camera_streams:
            self.camera_streams[camera_id]['stats'] = stats
    
    def emit_detection_event(self, camera_id: str, event_data: Dict):
        """
        Emit detection event to subscribed clients
        
        Args:
            camera_id: Camera ID
            event_data: Event data dictionary
        """
        self.socketio.emit('detection', event_data, room=camera_id)
    
    def emit_count_update(self, camera_id: str, counts: Dict):
        """
        Emit count update to subscribed clients
        
        Args:
            camera_id: Camera ID
            counts: Counting statistics
        """
        self.socketio.emit('count_update', {
            'camera_id': camera_id,
            'counts': counts,
            'timestamp': time.time()
        }, room=camera_id)
    
    def _generate_frames(self, camera_id: str):
        """
        Generator for MJPEG streaming
        
        Args:
            camera_id: Camera ID to stream
        """
        if camera_id not in self.camera_streams:
            return
        
        frame_getter = self.camera_streams[camera_id]['frame_getter']
        jpeg_quality = self.config.get('jpeg_quality', 70)
        
        while True:
            try:
                # Get frame from camera
                frame = frame_getter()
                
                if frame is None:
                    time.sleep(0.1)
                    continue
                
                # Encode to JPEG
                encode_params = [cv2.IMWRITE_JPEG_QUALITY, jpeg_quality]
                ret, jpeg = cv2.imencode('.jpg', frame, encode_params)
                
                if not ret:
                    continue
                
                # Yield frame in MJPEG format
                yield (b'--frame\r\n'
                       b'Content-Type: image/jpeg\r\n\r\n' + jpeg.tobytes() + b'\r\n')
                
            except GeneratorExit:
                # Client disconnected
                break
            except Exception as e:
                print(f"Error streaming {camera_id}: {e}")
                time.sleep(0.5)
    
    def set_callbacks(self, 
                     on_start: Optional[Callable] = None,
                     on_stop: Optional[Callable] = None,
                     on_config_update: Optional[Callable] = None):
        """
        Set callback functions for API actions
        
        Args:
            on_start: Callback for starting camera (camera_id)
            on_stop: Callback for stopping camera (camera_id)
            on_config_update: Callback for config update (camera_id, new_config)
        """
        if on_start:
            self.on_start_callback = on_start
        if on_stop:
            self.on_stop_callback = on_stop
        if on_config_update:
            self.on_config_update_callback = on_config_update
    
    def start(self, threaded: bool = True):
        """
        Start the server
        
        Args:
            threaded: Run in separate thread (default: True)
        """
        if self.running:
            print("Server already running")
            return
        
        self.running = True
        self.start_time = time.time()
        
        print(f"🚀 Starting server on http://{self.host}:{self.port}")
        
        if threaded:
            self.server_thread = threading.Thread(
                target=self._run_server,
                daemon=True,
                name="StreamingServer"
            )
            self.server_thread.start()
        else:
            self._run_server()
    
    def _run_server(self):
        """Run Flask-SocketIO server"""
        try:
            self.socketio.run(
                self.app,
                host=self.host,
                port=self.port,
                debug=False,
                use_reloader=False,
                log_output=False
            )
        except Exception as e:
            print(f"❌ Server error: {e}")
            self.running = False
    
    def stop(self):
        """Stop the server"""
        if not self.running:
            return
        
        self.running = False
        
        # Flask-SocketIO doesn't have built-in stop method
        # Server will stop when main thread exits
        
        print("✓ Server stopped")
    
    def is_running(self) -> bool:
        """Check if server is running"""
        return self.running
    
    def __repr__(self):
        return f"StreamingServer(host='{self.host}', port={self.port}, cameras={len(self.camera_streams)})"
