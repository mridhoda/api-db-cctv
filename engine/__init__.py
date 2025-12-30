"""
CCTV Detection Engine - Standalone Module
Portable object detection engine for CCTV streams
"""

__version__ = "1.0.0"
__author__ = "CCTV Detection Team"

from .core import CCTVDetectionEngine
from .camera_stream import CameraStream
from .detection_processor import DetectionProcessor
from .streaming_server import StreamingServer
from .output_plugin import OutputPlugin, DetectionEvent
from .config_manager import ConfigManager

__all__ = [
    'CCTVDetectionEngine',
    'CameraStream',
    'DetectionProcessor',
    'StreamingServer',
    'OutputPlugin',
    'DetectionEvent',
    'ConfigManager'
]
