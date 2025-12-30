"""
Output Plugin Interface & Built-in Plugins
Extensible system for exporting detection results
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import List, Dict, Any, Optional
from datetime import datetime
import threading
import queue
import time
import json


@dataclass
class DetectionEvent:
    """Detection event data structure"""
    camera_id: str
    timestamp: datetime
    event_type: str  # 'detection', 'count_update', 'status_change'
    
    # Detection data
    objects: List[Dict[str, Any]] = field(default_factory=list)
    frame_number: int = 0
    
    # Counting data
    counts: Dict[str, int] = field(default_factory=dict)  # e.g., {'loading': 42, 'rehab': 15}
    
    # Status data
    status: Optional[str] = None  # 'connected', 'disconnected', 'error'
    message: Optional[str] = None
    
    # Metadata
    metadata: Dict[str, Any] = field(default_factory=dict)
    
    def to_dict(self) -> dict:
        """Convert to dictionary for JSON serialization"""
        return {
            'camera_id': self.camera_id,
            'timestamp': self.timestamp.isoformat(),
            'event_type': self.event_type,
            'objects': self.objects,
            'frame_number': self.frame_number,
            'counts': self.counts,
            'status': self.status,
            'message': self.message,
            'metadata': self.metadata
        }
    
    def to_json(self) -> str:
        """Convert to JSON string"""
        return json.dumps(self.to_dict())


class OutputPlugin(ABC):
    """
    Abstract base class for output plugins
    All output plugins must inherit from this class
    """
    
    def __init__(self, config: Dict[str, Any]):
        self.config = config
        self.enabled = config.get('enabled', True)
        self.name = self.__class__.__name__
        self._running = False
        self._queue = queue.Queue(maxsize=1000)
        self._worker_thread = None
        
    def start(self):
        """Start plugin worker thread"""
        if self._running:
            return
        
        self._running = True
        self._worker_thread = threading.Thread(target=self._process_queue, daemon=True)
        self._worker_thread.start()
        print(f"✓ {self.name} started")
    
    def stop(self):
        """Stop plugin worker thread"""
        self._running = False
        if self._worker_thread:
            self._worker_thread.join(timeout=5)
        print(f"✓ {self.name} stopped")
    
    def emit(self, event: DetectionEvent):
        """Emit event to plugin (non-blocking)"""
        if not self.enabled:
            return
        
        try:
            self._queue.put_nowait(event)
        except queue.Full:
            print(f"⚠ {self.name} queue full, dropping event")
    
    def _process_queue(self):
        """Worker thread to process events"""
        while self._running:
            try:
                event = self._queue.get(timeout=1)
                
                # Route event to appropriate handler
                if event.event_type == 'detection':
                    self.on_detection_event(event)
                elif event.event_type == 'count_update':
                    self.on_count_update(event)
                elif event.event_type == 'status_change':
                    self.on_status_change(event)
                else:
                    self.on_custom_event(event)
                    
            except queue.Empty:
                continue
            except Exception as e:
                print(f"❌ Error in {self.name}: {e}")
    
    @abstractmethod
    def on_detection_event(self, event: DetectionEvent):
        """Handle detection event (objects detected)"""
        pass
    
    @abstractmethod
    def on_count_update(self, event: DetectionEvent):
        """Handle count update event (counting statistics changed)"""
        pass
    
    @abstractmethod
    def on_status_change(self, event: DetectionEvent):
        """Handle status change event (connection status, errors)"""
        pass
    
    def on_custom_event(self, event: DetectionEvent):
        """Handle custom event types (optional override)"""
        pass


class ConsoleOutputPlugin(OutputPlugin):
    """Simple console output for debugging"""
    
    def on_detection_event(self, event: DetectionEvent):
        print(f"[{event.camera_id}] Detection: {len(event.objects)} objects")
    
    def on_count_update(self, event: DetectionEvent):
        counts_str = ', '.join([f"{k}: {v}" for k, v in event.counts.items()])
        print(f"[{event.camera_id}] Counts: {counts_str}")
    
    def on_status_change(self, event: DetectionEvent):
        print(f"[{event.camera_id}] Status: {event.status} - {event.message}")


class FileLogPlugin(OutputPlugin):
    """Log events to file"""
    
    def __init__(self, config: Dict[str, Any]):
        super().__init__(config)
        self.log_file = config.get('log_file', 'detection_events.log')
        self.log_lock = threading.Lock()
    
    def _write_log(self, message: str):
        """Thread-safe file writing"""
        with self.log_lock:
            try:
                with open(self.log_file, 'a', encoding='utf-8') as f:
                    f.write(f"{datetime.now().isoformat()} - {message}\n")
            except Exception as e:
                print(f"❌ Error writing to log file: {e}")
    
    def on_detection_event(self, event: DetectionEvent):
        self._write_log(f"DETECTION [{event.camera_id}]: {len(event.objects)} objects")
    
    def on_count_update(self, event: DetectionEvent):
        counts_str = ', '.join([f"{k}={v}" for k, v in event.counts.items()])
        self._write_log(f"COUNT [{event.camera_id}]: {counts_str}")
    
    def on_status_change(self, event: DetectionEvent):
        self._write_log(f"STATUS [{event.camera_id}]: {event.status} - {event.message}")


class WebhookPlugin(OutputPlugin):
    """Send events to HTTP webhook"""
    
    def __init__(self, config: Dict[str, Any]):
        super().__init__(config)
        self.url = config.get('url')
        self.method = config.get('method', 'POST')
        self.headers = config.get('headers', {})
        self.timeout = config.get('timeout', 5)
        
        if not self.url:
            raise ValueError("WebhookPlugin requires 'url' in config")
    
    def _send_webhook(self, event: DetectionEvent):
        """Send event data to webhook"""
        try:
            import requests
            
            response = requests.request(
                method=self.method,
                url=self.url,
                json=event.to_dict(),
                headers=self.headers,
                timeout=self.timeout
            )
            
            if response.status_code >= 400:
                print(f"⚠ Webhook returned {response.status_code}: {response.text}")
        except Exception as e:
            print(f"❌ Webhook error: {e}")
    
    def on_detection_event(self, event: DetectionEvent):
        self._send_webhook(event)
    
    def on_count_update(self, event: DetectionEvent):
        self._send_webhook(event)
    
    def on_status_change(self, event: DetectionEvent):
        self._send_webhook(event)


class GoogleSheetsPlugin(OutputPlugin):
    """Export to Google Sheets"""
    
    def __init__(self, config: Dict[str, Any]):
        super().__init__(config)
        self.credentials_file = config.get('credentials')
        self.sheet_id = config.get('sheet_id')
        self.worksheet_name = config.get('worksheet', 'Sheet1')
        
        self.client = None
        self.worksheet = None
        self._connect()
    
    def _connect(self):
        """Connect to Google Sheets"""
        try:
            import gspread
            from oauth2client.service_account import ServiceAccountCredentials
            
            scope = ['https://spreadsheets.google.com/feeds',
                     'https://www.googleapis.com/auth/drive']
            
            creds = ServiceAccountCredentials.from_json_keyfile_name(
                self.credentials_file, scope
            )
            self.client = gspread.authorize(creds)
            
            spreadsheet = self.client.open_by_key(self.sheet_id)
            self.worksheet = spreadsheet.worksheet(self.worksheet_name)
            
            print(f"✓ Connected to Google Sheets: {self.worksheet_name}")
        except Exception as e:
            print(f"❌ Failed to connect to Google Sheets: {e}")
            self.enabled = False
    
    def on_detection_event(self, event: DetectionEvent):
        # Only log significant detections (not every frame)
        pass
    
    def on_count_update(self, event: DetectionEvent):
        """Log count updates to sheet"""
        if not self.worksheet:
            return
        
        try:
            row = [
                event.timestamp.strftime("%Y-%m-%d %H:%M:%S"),
                event.camera_id,
                event.counts.get('loading', 0),
                event.counts.get('rehab', 0),
                event.metadata.get('plate', 'N/A'),
                event.metadata.get('driver', 'N/A')
            ]
            
            self.worksheet.append_row(row)
        except Exception as e:
            print(f"❌ Error writing to Google Sheets: {e}")
    
    def on_status_change(self, event: DetectionEvent):
        # Optional: log status changes
        pass


class TelegramPlugin(OutputPlugin):
    """Send notifications to Telegram"""
    
    def __init__(self, config: Dict[str, Any]):
        super().__init__(config)
        self.bot_token = config.get('bot_token')
        self.chat_id = config.get('chat_id')
        self.notify_events = set(config.get('notify_events', ['status_change']))
        
        if not self.bot_token or not self.chat_id:
            raise ValueError("TelegramPlugin requires 'bot_token' and 'chat_id'")
    
    def _send_message(self, message: str):
        """Send message to Telegram"""
        try:
            import requests
            
            url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
            payload = {
                'chat_id': self.chat_id,
                'text': message,
                'parse_mode': 'Markdown'
            }
            
            response = requests.post(url, json=payload, timeout=5)
            if response.status_code != 200:
                print(f"⚠ Telegram returned {response.status_code}")
        except Exception as e:
            print(f"❌ Telegram error: {e}")
    
    def on_detection_event(self, event: DetectionEvent):
        if 'detection' in self.notify_events:
            msg = f"🔍 *Detection Alert*\nCamera: {event.camera_id}\nObjects: {len(event.objects)}"
            self._send_message(msg)
    
    def on_count_update(self, event: DetectionEvent):
        if 'count_update' in self.notify_events:
            counts = ', '.join([f"{k}: {v}" for k, v in event.counts.items()])
            msg = f"📊 *Count Update*\nCamera: {event.camera_id}\n{counts}"
            self._send_message(msg)
    
    def on_status_change(self, event: DetectionEvent):
        if 'status_change' in self.notify_events:
            icon = '✅' if event.status == 'connected' else '❌'
            msg = f"{icon} *Status Change*\nCamera: {event.camera_id}\nStatus: {event.status}\n{event.message or ''}"
            self._send_message(msg)


# Plugin factory
PLUGIN_REGISTRY = {
    'console': ConsoleOutputPlugin,
    'file_log': FileLogPlugin,
    'webhook': WebhookPlugin,
    'google_sheets': GoogleSheetsPlugin,
    'telegram': TelegramPlugin
}


def create_plugin(plugin_type: str, config: Dict[str, Any]) -> OutputPlugin:
    """Factory function to create plugins"""
    plugin_class = PLUGIN_REGISTRY.get(plugin_type)
    if not plugin_class:
        raise ValueError(f"Unknown plugin type: {plugin_type}")
    
    return plugin_class(config)
