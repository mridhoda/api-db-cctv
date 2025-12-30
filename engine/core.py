"""
Core Engine - Main orchestrator for CCTV Detection Engine
Ties together all components into a unified system
"""

import threading
import time
from typing import Dict, List, Optional, Any
from datetime import datetime
from pathlib import Path

from .camera_stream import CameraStream, ConnectionStatus
from .detection_processor import DetectionProcessor, CountingZone
from .streaming_server import StreamingServer
from .output_plugin import OutputPlugin, DetectionEvent, create_plugin
from .config_manager import ConfigManager


class CCTVDetectionEngine:
    """
    Main CCTV Detection Engine
    
    Orchestrates camera streams, detection processing, output plugins, and web server
    """
    
    def __init__(self, config_path: Optional[str] = None, config_dict: Optional[Dict] = None):
        """
        Initialize CCTV Detection Engine
        
        Args:
            config_path: Path to configuration file (.yaml or .json)
            config_dict: Configuration as dictionary (alternative to file)
        """
        # Load configuration
        if config_path:
            self.config_manager = ConfigManager(config_path)
        elif config_dict:
            self.config_manager = ConfigManager()
            self.config_manager.config = config_dict
            self.config_manager.validate()
        else:
            raise ValueError("Either config_path or config_dict must be provided")
        
        self.config = self.config_manager.config
        
        # Components
        self.cameras: Dict[str, CameraStream] = {}
        self.processors: Dict[str, DetectionProcessor] = {}
        self.processing_threads: Dict[str, threading.Thread] = {}
        self.output_plugins: List[OutputPlugin] = []
        self.streaming_server: Optional[StreamingServer] = None
        
        # State
        self.running_cameras: set = set()
        self.engine_running = False
        
        # Statistics
        self.start_time = 0
        
        # Initialize
        self._initialize()
        
        print(f"✓ CCTV Detection Engine initialized: {self.config.get('engine', {}).get('name', 'Unnamed')}")
    
    def _initialize(self):
        """Initialize all components"""
        # Initialize cameras (but don't start yet)
        for camera_config in self.config_manager.get_enabled_cameras():
            self._create_camera(camera_config)
        
        # Initialize output plugins
        for output_config in self.config_manager.get_enabled_outputs():
            self._create_output_plugin(output_config)
        
        # Initialize streaming server if enabled
        server_config = self.config_manager.get_server_config()
        if server_config.get('streaming_enabled', True):
            self._create_streaming_server(server_config)
    
    def _create_camera(self, camera_config: Dict):
        """Create camera stream and detection processor"""
        camera_id = camera_config['id']
        
        print(f"Setting up camera: {camera_id}")
        
        # Create camera stream
        stream_config = camera_config.get('stream_config', {})
        camera = CameraStream(
            camera_id=camera_id,
            source=camera_config['source'],
            config=stream_config
        )
        self.cameras[camera_id] = camera
        
        # Create detection processor
        detection_config = camera_config.get('detection', {})
        if detection_config and 'model' in detection_config:
            processor = DetectionProcessor(
                model_path=detection_config['model'],
                config=detection_config
            )
            
            # Setup counting zones
            counting_config = camera_config.get('counting', {})
            if counting_config:
                zones = counting_config.get('zones', [])
                for zone_cfg in zones:
                    if zone_cfg.get('type') == 'line':
                        start, end = zone_cfg['points']
                        processor.add_counting_line(
                            start=tuple(start),
                            end=tuple(end),
                            direction=zone_cfg.get('direction', 'left_to_right'),
                            label=zone_cfg.get('label', 'count')
                        )
            
            self.processors[camera_id] = processor
        
        print(f"✓ Camera created: {camera_id}")
    
    def _create_output_plugin(self, output_config: Dict):
        """Create and register output plugin"""
        plugin_type = output_config['type']
        plugin_config = output_config.get('config', {})
        plugin_config['enabled'] = output_config.get('enabled', True)
        
        try:
            plugin = create_plugin(plugin_type, plugin_config)
            self.output_plugins.append(plugin)
            print(f"✓ Output plugin created: {plugin_type}")
        except Exception as e:
            print(f"❌ Failed to create output plugin '{plugin_type}': {e}")
    
    def _create_streaming_server(self, server_config: Dict):
        """Create streaming server"""
        self.streaming_server = StreamingServer(
            host=server_config.get('host', '0.0.0.0'),
            port=server_config.get('port', 8080),
            config=server_config
        )
        
        # Register cameras
        for camera_id in self.cameras:
            self.streaming_server.register_camera(
                camera_id=camera_id,
                frame_getter=lambda cid=camera_id: self._get_camera_frame(cid),
                metadata={'name': camera_id}
            )
        
        # Set callbacks
        self.streaming_server.set_callbacks(
            on_start=self.start_camera,
            on_stop=self.stop_camera
        )
        
        print(f"✓ Streaming server created")
    
    def start(self, camera_ids: Optional[List[str]] = None):
        """
        Start the engine
        
        Args:
            camera_ids: List of camera IDs to start (None = all cameras)
        """
        if self.engine_running:
            print("Engine already running")
            return
        
        self.engine_running = True
        self.start_time = time.time()
        
        print("=" * 60)
        print("🚀 Starting CCTV Detection Engine")
        print("=" * 60)
        
        # Start output plugins
        for plugin in self.output_plugins:
            plugin.start()
        
        # Start streaming server
        if self.streaming_server:
            self.streaming_server.start(threaded=True)
            time.sleep(1)  # Give server time to start
            print(f"🌐 Web interface: http://localhost:{self.streaming_server.port}")
        
        # Start cameras
        cameras_to_start = camera_ids if camera_ids else list(self.cameras.keys())
        for camera_id in cameras_to_start:
            self.start_camera(camera_id)
        
        print("=" * 60)
        print(f"✓ Engine started with {len(self.running_cameras)} camera(s)")
        print("Press Ctrl+C to stop")
        print("=" * 60)
    
    def start_camera(self, camera_id: str):
        """Start specific camera"""
        if camera_id not in self.cameras:
            print(f"❌ Camera not found: {camera_id}")
            return False
        
        if camera_id in self.running_cameras:
            print(f"Camera {camera_id} already running")
            return False
        
        print(f"\nStarting camera: {camera_id}")
        
        # Start camera stream
        camera = self.cameras[camera_id]
        if not camera.start():
            print(f"❌ Failed to start camera: {camera_id}")
            self._emit_event(DetectionEvent(
                camera_id=camera_id,
                timestamp=datetime.now(),
                event_type='status_change',
                status='error',
                message='Failed to start camera'
            ))
            return False
        
        # Start processing thread
        self.running_cameras.add(camera_id)
        thread = threading.Thread(
            target=self._processing_loop,
            args=(camera_id,),
            daemon=True,
            name=f"ProcessingLoop-{camera_id}"
        )
        self.processing_threads[camera_id] = thread
        thread.start()
        
        # Update server status
        if self.streaming_server:
            self.streaming_server.update_camera_status(camera_id, 'connected')
        
        # Emit event
        self._emit_event(DetectionEvent(
            camera_id=camera_id,
            timestamp=datetime.now(),
            event_type='status_change',
            status='connected',
            message='Camera started successfully'
        ))
        
        print(f"✓ Camera started: {camera_id}")
        return True
    
    def stop_camera(self, camera_id: str):
        """Stop specific camera"""
        if camera_id not in self.running_cameras:
            return
        
        print(f"Stopping camera: {camera_id}")
        
        # Remove from running set
        self.running_cameras.remove(camera_id)
        
        # Stop camera
        camera = self.cameras[camera_id]
        camera.stop()
        
        # Wait for processing thread
        if camera_id in self.processing_threads:
            self.processing_threads[camera_id].join(timeout=5)
            del self.processing_threads[camera_id]
        
        # Update server status
        if self.streaming_server:
            self.streaming_server.update_camera_status(camera_id, 'disconnected')
        
        # Emit event
        self._emit_event(DetectionEvent(
            camera_id=camera_id,
            timestamp=datetime.now(),
            event_type='status_change',
            status='disconnected',
            message='Camera stopped'
        ))
        
        print(f"✓ Camera stopped: {camera_id}")
    
    def stop(self):
        """Stop the engine"""
        if not self.engine_running:
            return
        
        print("\n" + "=" * 60)
        print("🛑 Stopping CCTV Detection Engine")
        print("=" * 60)
        
        self.engine_running = False
        
        # Stop all cameras
        for camera_id in list(self.running_cameras):
            self.stop_camera(camera_id)
        
        # Stop streaming server
        if self.streaming_server:
            self.streaming_server.stop()
        
        # Stop output plugins
        for plugin in self.output_plugins:
            plugin.stop()
        
        print("✓ Engine stopped")
    
    def _processing_loop(self, camera_id: str):
        """Main processing loop for a camera"""
        camera = self.cameras[camera_id]
        processor = self.processors.get(camera_id)
        
        last_count_update = time.time()
        count_update_interval = 2.0  # Emit count updates every 2 seconds
        
        print(f"[{camera_id}] Processing loop started")
        
        while camera_id in self.running_cameras and self.engine_running:
            try:
                # Get frame from camera
                frame = camera.get_frame_nowait()
                
                if frame is None:
                    time.sleep(0.01)
                    continue
                
                # Process with detection
                if processor:
                    result = processor.process_frame(frame)
                    
                    # Emit detection event (if there are objects)
                    if len(result.detections) > 0:
                        objects = [
                            {
                                'class': det.class_name,
                                'confidence': det.confidence,
                                'bbox': det.bbox,
                                'track_id': det.track_id
                            }
                            for det in result.detections
                        ]
                        
                        event = DetectionEvent(
                            camera_id=camera_id,
                            timestamp=datetime.now(),
                            event_type='detection',
                            objects=objects,
                            frame_number=result.frame_number
                        )
                        
                        # Emit via WebSocket (but not to all plugins)
                        if self.streaming_server:
                            self.streaming_server.emit_detection_event(camera_id, event.to_dict())
                    
                    # Emit count update (periodic)
                    if time.time() - last_count_update >= count_update_interval:
                        event = DetectionEvent(
                            camera_id=camera_id,
                            timestamp=datetime.now(),
                            event_type='count_update',
                            counts=result.counts
                        )
                        self._emit_event(event)
                        
                        # Also emit via WebSocket
                        if self.streaming_server:
                            self.streaming_server.emit_count_update(camera_id, result.counts)
                        
                        last_count_update = time.time()
                    
                    # Update server stats
                    if self.streaming_server:
                        stats = processor.get_statistics()
                        stream_stats = camera.get_stats()
                        combined_stats = {
                            **stats,
                            'stream_fps': stream_stats.fps,
                            'latency_ms': stream_stats.latency_ms
                        }
                        self.streaming_server.update_camera_stats(camera_id, combined_stats)
                
                # Small delay to prevent CPU overload
                time.sleep(0.001)
                
            except Exception as e:
                print(f"[{camera_id}] Error in processing loop: {e}")
                time.sleep(0.1)
        
        print(f"[{camera_id}] Processing loop ended")
    
    def _get_camera_frame(self, camera_id: str) -> Optional[Any]:
        """Get annotated frame for streaming"""
        if camera_id not in self.processors:
            # No processor, return raw frame
            return self.cameras[camera_id].get_frame_nowait()
        
        # Return would be from processor's last annotated frame
        # For now, get raw frame and process on-demand
        frame = self.cameras[camera_id].get_frame_nowait()
        if frame is None:
            return None
        
        # Process and return annotated frame
        processor = self.processors[camera_id]
        result = processor.process_frame(frame)
        return result.annotated_frame
    
    def _emit_event(self, event: DetectionEvent):
        """Emit event to all output plugins"""
        for plugin in self.output_plugins:
            try:
                plugin.emit(event)
            except Exception as e:
                print(f"Error emitting to {plugin.name}: {e}")
    
    def get_stats(self, camera_id: Optional[str] = None) -> Dict[str, Any]:
        """
        Get statistics
        
        Args:
            camera_id: Specific camera ID (None = all cameras)
            
        Returns:
            Statistics dictionary
        """
        if camera_id:
            # Single camera stats
            if camera_id not in self.cameras:
                return {}
            
            camera_stats = self.cameras[camera_id].get_stats()
            processor_stats = self.processors[camera_id].get_statistics() if camera_id in self.processors else {}
            
            return {
                'camera_id': camera_id,
                'status': self.cameras[camera_id].get_status().value,
                'stream': camera_stats.__dict__,
                'detection': processor_stats
            }
        else:
            # All cameras stats
            return {
                'engine': {
                    'uptime': time.time() - self.start_time if self.start_time > 0 else 0,
                    'running_cameras': len(self.running_cameras),
                    'total_cameras': len(self.cameras)
                },
                'cameras': {
                    cam_id: self.get_stats(cam_id)
                    for cam_id in self.cameras
                }
            }
    
    def register_output_plugin(self, plugin: OutputPlugin):
        """
        Register additional output plugin at runtime
        
        Args:
            plugin: OutputPlugin instance
        """
        self.output_plugins.append(plugin)
        if self.engine_running:
            plugin.start()
        print(f"✓ Output plugin registered: {plugin.name}")
    
    def get_camera_ids(self) -> List[str]:
        """Get list of all camera IDs"""
        return list(self.cameras.keys())
    
    def is_running(self) -> bool:
        """Check if engine is running"""
        return self.engine_running
    
    def run_forever(self):
        """Run engine forever (blocking)"""
        self.start()
        
        try:
            while self.engine_running:
                time.sleep(1)
        except KeyboardInterrupt:
            print("\nReceived interrupt signal")
        finally:
            self.stop()
    
    def __repr__(self):
        return f"CCTVDetectionEngine(cameras={len(self.cameras)}, running={self.engine_running})"


# Quick start helper function
def create_engine_from_file(config_path: str) -> CCTVDetectionEngine:
    """
    Create engine from configuration file
    
    Args:
        config_path: Path to config file (.yaml or .json)
        
    Returns:
        Initialized CCTVDetectionEngine
    """
    return CCTVDetectionEngine(config_path=config_path)
