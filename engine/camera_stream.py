"""
Camera Stream Handler
Manages RTSP/USB/File video streams with optimization and resilience
"""

import cv2
import numpy as np
import threading
import time
import queue
from typing import Optional, Dict, Any, Tuple
from dataclasses import dataclass
from enum import Enum


class ConnectionStatus(Enum):
    """Connection status states"""
    DISCONNECTED = "disconnected"
    CONNECTING = "connecting"
    CONNECTED = "connected"
    ERROR = "error"
    RECONNECTING = "reconnecting"


@dataclass
class StreamStats:
    """Stream statistics"""
    fps: float = 0.0
    frame_count: int = 0
    dropped_frames: int = 0
    latency_ms: float = 0.0
    bitrate_mbps: float = 0.0
    resolution: Tuple[int, int] = (0, 0)
    connection_uptime: float = 0.0
    reconnect_count: int = 0


class CameraStream:
    """
    Handles single camera stream with optimization and resilience
    Supports RTSP, USB cameras, and video files
    """
    
    def __init__(self, camera_id: str, source: str, config: Optional[Dict[str, Any]] = None):
        """
        Initialize camera stream
        
        Args:
            camera_id: Unique identifier for this camera
            source: Video source (RTSP URL, camera index, or file path)
            config: Configuration dictionary with optional parameters:
                - buffer_size: Frame buffer size (default: 1)
                - frame_skip: Skip N frames for low latency (default: 0)
                - reconnect_delay: Seconds between reconnect attempts (default: 2)
                - max_reconnect_attempts: Max reconnection tries (default: 10)
                - timeout: Connection timeout seconds (default: 10)
                - transport: RTSP transport ('tcp' or 'udp', default: 'tcp')
                - resolution: Desired resolution tuple (width, height)
                - fps: Desired FPS (default: None - use source FPS)
        """
        self.camera_id = camera_id
        self.source = source
        self.config = config or {}
        
        # Configuration
        self.buffer_size = self.config.get('buffer_size', 1)
        self.frame_skip = self.config.get('frame_skip', 0)
        self.reconnect_delay = self.config.get('reconnect_delay', 2)
        self.max_reconnect_attempts = self.config.get('max_reconnect_attempts', 10)
        self.timeout = self.config.get('timeout', 10)
        self.transport = self.config.get('transport', 'tcp')
        self.desired_resolution = self.config.get('resolution')
        self.desired_fps = self.config.get('fps')
        
        # State
        self.cap: Optional[cv2.VideoCapture] = None
        self.status = ConnectionStatus.DISCONNECTED
        self.running = False
        self.stats = StreamStats()
        
        # Threading
        self.lock = threading.Lock()
        self.frame_queue = queue.Queue(maxsize=5)
        self.capture_thread: Optional[threading.Thread] = None
        
        # Circuit breaker
        self.consecutive_failures = 0
        self.last_successful_frame = time.time()
        self.connection_start_time = 0
        
        # Frame data
        self.current_frame: Optional[np.ndarray] = None
        self.frame_timestamp = 0
        
    def connect(self) -> bool:
        """
        Establish connection to video source
        
        Returns:
            True if connection successful, False otherwise
        """
        print(f"[{self.camera_id}] Connecting to {self._source_description()}...")
        self.status = ConnectionStatus.CONNECTING
        
        try:
            # Set OpenCV environment variables for low latency RTSP
            if self.source.startswith('rtsp'):
                import os
                os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = (
                    f"rtsp_transport;{self.transport}|"
                    "max_delay;0|"
                    "fflags;nobuffer|"
                    "flags;low_delay|"
                    "reorder_queue_size;0"
                )
            
            # Create video capture
            self.cap = cv2.VideoCapture(self.source, cv2.CAP_FFMPEG)
            
            if not self.cap.isOpened():
                raise Exception("Failed to open video source")
            
            # Configure buffer
            self.cap.set(cv2.CAP_PROP_BUFFERSIZE, self.buffer_size)
            
            # Set desired resolution if specified
            if self.desired_resolution:
                width, height = self.desired_resolution
                self.cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
                self.cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
            
            # Set desired FPS if specified
            if self.desired_fps:
                self.cap.set(cv2.CAP_PROP_FPS, self.desired_fps)
            
            # Test read
            start_time = time.time()
            while time.time() - start_time < self.timeout:
                ret, test_frame = self.cap.read()
                if ret and test_frame is not None:
                    # Success!
                    self.status = ConnectionStatus.CONNECTED
                    self.connection_start_time = time.time()
                    self.consecutive_failures = 0
                    self.stats.reconnect_count += 1
                    
                    # Get actual resolution
                    height, width = test_frame.shape[:2]
                    self.stats.resolution = (width, height)
                    
                    print(f"[{self.camera_id}] ✓ Connected - Resolution: {width}x{height}")
                    return True
                
                time.sleep(0.5)
            
            raise Exception("Connection timeout - no frames received")
            
        except Exception as e:
            self.status = ConnectionStatus.ERROR
            print(f"[{self.camera_id}] ❌ Connection failed: {e}")
            self._cleanup_capture()
            return False
    
    def start(self) -> bool:
        """
        Start capture thread
        
        Returns:
            True if started successfully
        """
        if self.running:
            print(f"[{self.camera_id}] Already running")
            return True
        
        if not self.connect():
            return False
        
        self.running = True
        self.capture_thread = threading.Thread(
            target=self._capture_loop,
            daemon=True,
            name=f"CameraStream-{self.camera_id}"
        )
        self.capture_thread.start()
        
        print(f"[{self.camera_id}] ✓ Started")
        return True
    
    def stop(self):
        """Stop capture thread and disconnect"""
        self.running = False
        
        if self.capture_thread:
            self.capture_thread.join(timeout=5)
        
        self._cleanup_capture()
        self.status = ConnectionStatus.DISCONNECTED
        
        print(f"[{self.camera_id}] ✓ Stopped")
    
    def get_frame(self, timeout: float = 1.0) -> Optional[np.ndarray]:
        """
        Get latest frame (blocking with timeout)
        
        Args:
            timeout: Maximum wait time in seconds
            
        Returns:
            Frame as numpy array or None if timeout/error
        """
        try:
            return self.frame_queue.get(timeout=timeout)
        except queue.Empty:
            return None
    
    def get_frame_nowait(self) -> Optional[np.ndarray]:
        """
        Get latest frame (non-blocking)
        
        Returns:
            Frame as numpy array or None if not available
        """
        with self.lock:
            return self.current_frame.copy() if self.current_frame is not None else None
    
    def get_stats(self) -> StreamStats:
        """Get current stream statistics"""
        stats = self.stats
        if self.connection_start_time > 0:
            stats.connection_uptime = time.time() - self.connection_start_time
        return stats
    
    def get_status(self) -> ConnectionStatus:
        """Get current connection status"""
        return self.status
    
    def is_connected(self) -> bool:
        """Check if stream is connected and healthy"""
        return self.status == ConnectionStatus.CONNECTED and self.running
    
    def _capture_loop(self):
        """Main capture loop (runs in separate thread)"""
        frame_times = []
        last_fps_calc = time.time()
        
        while self.running:
            # Check if we need to reconnect
            if not self.cap or not self.cap.isOpened():
                print(f"[{self.camera_id}] Connection lost, attempting reconnect...")
                self.status = ConnectionStatus.RECONNECTING
                
                if not self._reconnect():
                    break
                continue
            
            try:
                frame_start = time.time()
                
                # Use grab() + retrieve() for frame skipping
                for _ in range(self.frame_skip):
                    if not self.cap.grab():
                        raise Exception("Failed to grab frame")
                
                ret, frame = self.cap.retrieve()
                
                if not ret or frame is None:
                    self.consecutive_failures += 1
                    
                    if self.consecutive_failures >= 10:
                        raise Exception("Too many consecutive frame read failures")
                    
                    time.sleep(0.05)
                    continue
                
                # Success - reset failure counter
                self.consecutive_failures = 0
                self.last_successful_frame = time.time()
                
                # Update stats
                self.stats.frame_count += 1
                frame_times.append(time.time())
                
                # Calculate FPS every second
                if time.time() - last_fps_calc >= 1.0:
                    if len(frame_times) > 1:
                        time_diff = frame_times[-1] - frame_times[0]
                        self.stats.fps = len(frame_times) / time_diff if time_diff > 0 else 0
                    frame_times.clear()
                    last_fps_calc = time.time()
                
                # Calculate latency
                self.stats.latency_ms = (time.time() - frame_start) * 1000
                
                # Store frame
                with self.lock:
                    self.current_frame = frame
                    self.frame_timestamp = time.time()
                
                # Put in queue (non-blocking, drop if full)
                try:
                    self.frame_queue.put_nowait(frame)
                except queue.Full:
                    self.stats.dropped_frames += 1
                    # Remove oldest frame and try again
                    try:
                        self.frame_queue.get_nowait()
                        self.frame_queue.put_nowait(frame)
                    except:
                        pass
                
            except Exception as e:
                print(f"[{self.camera_id}] Error in capture loop: {e}")
                self.consecutive_failures += 1
                
                if self.consecutive_failures >= 5:
                    print(f"[{self.camera_id}] Too many errors, triggering reconnect...")
                    self._cleanup_capture()
                    if not self._reconnect():
                        break
                
                time.sleep(0.1)
    
    def _reconnect(self) -> bool:
        """Attempt to reconnect to video source"""
        for attempt in range(self.max_reconnect_attempts):
            print(f"[{self.camera_id}] Reconnect attempt {attempt + 1}/{self.max_reconnect_attempts}")
            
            self._cleanup_capture()
            time.sleep(self.reconnect_delay)
            
            if self.connect():
                return True
        
        print(f"[{self.camera_id}] ❌ Max reconnect attempts reached, giving up")
        self.status = ConnectionStatus.ERROR
        self.running = False
        return False
    
    def _cleanup_capture(self):
        """Release video capture resources"""
        if self.cap:
            try:
                self.cap.release()
            except:
                pass
            self.cap = None
    
    def _source_description(self) -> str:
        """Get human-readable source description"""
        if self.source.startswith('rtsp'):
            return "RTSP stream"
        elif self.source.isdigit():
            return f"USB camera {self.source}"
        else:
            return f"Video file"
    
    def __repr__(self):
        return f"CameraStream(id='{self.camera_id}', status={self.status.value}, fps={self.stats.fps:.1f})"
