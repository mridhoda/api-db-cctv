"""
Detection Processor
YOLO-based object detection with counting logic
"""

import cv2
import numpy as np
from typing import List, Dict, Any, Optional, Tuple
from dataclasses import dataclass, field
from collections import deque
import time


@dataclass
class DetectionResult:
    """Single detection result"""
    class_id: int
    class_name: str
    confidence: float
    bbox: Tuple[int, int, int, int]  # x, y, w, h
    center: Tuple[int, int]  # x, y
    track_id: Optional[int] = None


@dataclass
class CountingZone:
    """Counting zone configuration"""
    zone_type: str  # 'line', 'polygon'
    points: List[Tuple[int, int]]
    direction: Optional[str] = None  # 'left_to_right', 'right_to_left', 'up', 'down'
    label: str = "Zone"


@dataclass
class ProcessingResult:
    """Frame processing result"""
    frame: np.ndarray
    detections: List[DetectionResult]
    annotated_frame: np.ndarray
    counts: Dict[str, int] = field(default_factory=dict)
    processing_time_ms: float = 0.0
    frame_number: int = 0


class DetectionProcessor:
    """
    Processes video frames with YOLO detection and counting logic
    """
    
    def __init__(self, model_path: str, config: Optional[Dict[str, Any]] = None):
        """
        Initialize detection processor
        
        Args:
            model_path: Path to YOLO model (.pt, .onnx, or .engine)
            config: Configuration dictionary:
                - confidence: Detection confidence threshold (default: 0.25)
                - iou: NMS IoU threshold (default: 0.45)
                - classes: List of class IDs to detect (default: None = all)
                - device: Device to use ('cpu', 'cuda', '0', '1', etc.)
                - imgsz: Input image size (default: 640)
                - max_det: Maximum detections per frame (default: 300)
                - tracker: Enable tracking ('bytetrack', 'botsort', None)
        """
        self.model_path = model_path
        self.config = config or {}
        
        # Detection config
        self.confidence = self.config.get('confidence', 0.25)
        self.iou = self.config.get('iou', 0.45)
        self.classes = self.config.get('classes')
        self.device = self.config.get('device', '0')
        self.imgsz = self.config.get('imgsz', 640)
        self.max_det = self.config.get('max_det', 300)
        self.tracker = self.config.get('tracker')
        
        # Load model
        self.model = None
        self._load_model()
        
        # Counting zones
        self.counting_zones: List[CountingZone] = []
        
        # Tracking data for counting
        self.tracked_objects: Dict[int, Dict] = {}  # track_id -> data
        self.counted_ids: set = set()  # IDs that already crossed the line
        
        # Statistics
        self.frame_count = 0
        self.total_detections = 0
        self.counts = {}  # zone_label -> count
        
        # Performance
        self.processing_times = deque(maxlen=30)
        
    def _load_model(self):
        """Load YOLO model"""
        try:
            from ultralytics import YOLO
            
            print(f"Loading model: {self.model_path}")
            self.model = YOLO(self.model_path)
            
            # Warm up model
            dummy_frame = np.zeros((640, 640, 3), dtype=np.uint8)
            self.model.predict(
                dummy_frame,
                conf=self.confidence,
                iou=self.iou,
                device=self.device,
                verbose=False
            )
            
            print(f"✓ Model loaded on device: {self.device}")
            
        except Exception as e:
            print(f"❌ Failed to load model: {e}")
            raise
    
    def add_counting_zone(self, zone: CountingZone):
        """Add a counting zone"""
        self.counting_zones.append(zone)
        self.counts[zone.label] = 0
        print(f"✓ Added counting zone: {zone.label} ({zone.zone_type})")
    
    def add_counting_line(self, 
                          start: Tuple[int, int], 
                          end: Tuple[int, int],
                          direction: str,
                          label: str):
        """
        Add a counting line
        
        Args:
            start: Line start point (x, y)
            end: Line end point (x, y)
            direction: 'left_to_right' or 'right_to_left'
            label: Zone label (e.g., 'loading', 'rehab')
        """
        zone = CountingZone(
            zone_type='line',
            points=[start, end],
            direction=direction,
            label=label
        )
        self.add_counting_zone(zone)
    
    def process_frame(self, frame: np.ndarray) -> ProcessingResult:
        """
        Process single frame with detection and counting
        
        Args:
            frame: Input frame (BGR)
            
        Returns:
            ProcessingResult with detections and annotated frame
        """
        start_time = time.time()
        self.frame_count += 1
        
        # Run detection
        detections = self._detect(frame)
        
        # Apply counting logic
        if self.counting_zones:
            self._update_counts(detections)
        
        # Annotate frame
        annotated_frame = self._annotate_frame(frame.copy(), detections)
        
        # Calculate processing time
        processing_time = (time.time() - start_time) * 1000
        self.processing_times.append(processing_time)
        
        result = ProcessingResult(
            frame=frame,
            detections=detections,
            annotated_frame=annotated_frame,
            counts=self.counts.copy(),
            processing_time_ms=processing_time,
            frame_number=self.frame_count
        )
        
        return result
    
    def _detect(self, frame: np.ndarray) -> List[DetectionResult]:
        """Run YOLO detection on frame"""
        if self.model is None:
            return []
        
        try:
            # Run inference
            if self.tracker:
                # With tracking
                results = self.model.track(
                    frame,
                    conf=self.confidence,
                    iou=self.iou,
                    classes=self.classes,
                    device=self.device,
                    imgsz=self.imgsz,
                    max_det=self.max_det,
                    tracker=f"{self.tracker}.yaml",
                    persist=True,
                    verbose=False
                )
            else:
                # Without tracking
                results = self.model.predict(
                    frame,
                    conf=self.confidence,
                    iou=self.iou,
                    classes=self.classes,
                    device=self.device,
                    imgsz=self.imgsz,
                    max_det=self.max_det,
                    verbose=False
                )
            
            # Parse results
            detections = []
            
            if results and len(results) > 0:
                result = results[0]
                boxes = result.boxes
                
                for i in range(len(boxes)):
                    box = boxes[i]
                    
                    # Get box data
                    x1, y1, x2, y2 = box.xyxy[0].cpu().numpy()
                    conf = float(box.conf[0])
                    cls_id = int(box.cls[0])
                    
                    # Get class name
                    cls_name = self.model.names[cls_id] if cls_id in self.model.names else str(cls_id)
                    
                    # Get track ID if available
                    track_id = None
                    if hasattr(box, 'id') and box.id is not None:
                        track_id = int(box.id[0])
                    
                    # Calculate center
                    center_x = int((x1 + x2) / 2)
                    center_y = int((y1 + y2) / 2)
                    
                    # Create detection result
                    detection = DetectionResult(
                        class_id=cls_id,
                        class_name=cls_name,
                        confidence=conf,
                        bbox=(int(x1), int(y1), int(x2 - x1), int(y2 - y1)),
                        center=(center_x, center_y),
                        track_id=track_id
                    )
                    
                    detections.append(detection)
            
            self.total_detections += len(detections)
            return detections
            
        except Exception as e:
            print(f"Error in detection: {e}")
            return []
    
    def _update_counts(self, detections: List[DetectionResult]):
        """Update counting based on detections crossing zones"""
        for detection in detections:
            if detection.track_id is None:
                continue
            
            track_id = detection.track_id
            center = detection.center
            
            # Update tracked object history
            if track_id not in self.tracked_objects:
                self.tracked_objects[track_id] = {
                    'history': deque(maxlen=30),
                    'counted_zones': set()
                }
            
            self.tracked_objects[track_id]['history'].append(center)
            
            # Check each counting zone
            for zone in self.counting_zones:
                zone_key = f"{track_id}_{zone.label}"
                
                if zone_key in self.counted_ids:
                    continue  # Already counted in this zone
                
                if zone.zone_type == 'line':
                    if self._check_line_crossing(track_id, zone):
                        self.counts[zone.label] += 1
                        self.counted_ids.add(zone_key)
                        print(f"✓ Object {track_id} crossed {zone.label}: {self.counts[zone.label]}")
    
    def _check_line_crossing(self, track_id: int, zone: CountingZone) -> bool:
        """Check if object crossed counting line"""
        history = self.tracked_objects[track_id]['history']
        
        if len(history) < 2:
            return False
        
        # Get line points
        p1, p2 = zone.points
        
        # Check last two positions
        prev_pos = history[-2]
        curr_pos = history[-1]
        
        # Check if line segment (prev_pos, curr_pos) intersects with (p1, p2)
        if self._line_intersection(prev_pos, curr_pos, p1, p2):
            # Check direction
            if zone.direction == 'left_to_right':
                # Object should move from left to right
                return curr_pos[0] > prev_pos[0]
            elif zone.direction == 'right_to_left':
                # Object should move from right to left
                return curr_pos[0] < prev_pos[0]
            else:
                return True  # Any direction
        
        return False
    
    def _line_intersection(self, p1, p2, p3, p4) -> bool:
        """Check if line segments (p1,p2) and (p3,p4) intersect"""
        x1, y1 = p1
        x2, y2 = p2
        x3, y3 = p3
        x4, y4 = p4
        
        denom = (x1 - x2) * (y3 - y4) - (y1 - y2) * (x3 - x4)
        if abs(denom) < 1e-10:
            return False  # Parallel lines
        
        t = ((x1 - x3) * (y3 - y4) - (y1 - y3) * (x3 - x4)) / denom
        u = -((x1 - x2) * (y1 - y3) - (y1 - y2) * (x1 - x3)) / denom
        
        return 0 <= t <= 1 and 0 <= u <= 1
    
    def _annotate_frame(self, frame: np.ndarray, detections: List[DetectionResult]) -> np.ndarray:
        """Draw detection boxes and counting zones on frame"""
        # Draw counting zones
        for zone in self.counting_zones:
            if zone.zone_type == 'line':
                p1, p2 = zone.points
                cv2.line(frame, p1, p2, (0, 255, 0), 3)
                
                # Draw label
                mid_point = ((p1[0] + p2[0]) // 2, (p1[1] + p2[1]) // 2)
                label_text = f"{zone.label}: {self.counts.get(zone.label, 0)}"
                cv2.putText(frame, label_text, 
                           (mid_point[0], mid_point[1] - 10),
                           cv2.FONT_HERSHEY_SIMPLEX, 1.0, (0, 255, 0), 2)
        
        # Draw detections
        for det in detections:
            x, y, w, h = det.bbox
            
            # Draw box
            cv2.rectangle(frame, (x, y), (x + w, y + h), (0, 255, 255), 2)
            
            # Draw label
            label = f"{det.class_name} {det.confidence:.2f}"
            if det.track_id is not None:
                label = f"ID:{det.track_id} {label}"
            
            cv2.putText(frame, label, (x, y - 10),
                       cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 255), 2)
            
            # Draw center point
            cv2.circle(frame, det.center, 5, (255, 0, 0), -1)
        
        # Draw stats overlay
        avg_time = sum(self.processing_times) / len(self.processing_times) if self.processing_times else 0
        fps = 1000 / avg_time if avg_time > 0 else 0
        
        stats_text = [
            f"Frame: {self.frame_count}",
            f"Objects: {len(detections)}",
            f"FPS: {fps:.1f}",
            f"Time: {avg_time:.1f}ms"
        ]
        
        y_offset = 30
        for text in stats_text:
            cv2.putText(frame, text, (10, y_offset),
                       cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
            y_offset += 30
        
        return frame
    
    def get_statistics(self) -> Dict[str, Any]:
        """Get detection statistics"""
        avg_time = sum(self.processing_times) / len(self.processing_times) if self.processing_times else 0
        
        return {
            'frame_count': self.frame_count,
            'total_detections': self.total_detections,
            'counts': self.counts.copy(),
            'avg_processing_time_ms': avg_time,
            'fps': 1000 / avg_time if avg_time > 0 else 0,
            'tracked_objects': len(self.tracked_objects)
        }
    
    def reset_counts(self):
        """Reset all counting statistics"""
        self.counts = {zone.label: 0 for zone in self.counting_zones}
        self.counted_ids.clear()
        self.tracked_objects.clear()
        print("✓ Counts reset")
    
    def __repr__(self):
        return f"DetectionProcessor(model='{self.model_path}', frames={self.frame_count}, detections={self.total_detections})"
