"""
Configuration Manager
Handles loading and validation of engine configuration from YAML/JSON files
"""

import json
import os
from pathlib import Path
from typing import Dict, Any, Optional, List
import copy


class ConfigManager:
    """
    Manages configuration loading, validation, and access
    Supports both YAML and JSON formats
    """
    
    def __init__(self, config_path: Optional[str] = None):
        """
        Initialize configuration manager
        
        Args:
            config_path: Path to configuration file (.yaml, .yml, or .json)
        """
        self.config_path = config_path
        self.config: Dict[str, Any] = {}
        self._defaults = self._get_defaults()
        
        if config_path:
            self.load(config_path)
    
    def load(self, config_path: str) -> Dict[str, Any]:
        """
        Load configuration from file
        
        Args:
            config_path: Path to config file
            
        Returns:
            Loaded configuration dictionary
            
        Raises:
            FileNotFoundError: If config file doesn't exist
            ValueError: If config format is invalid
        """
        config_path = Path(config_path)
        
        if not config_path.exists():
            raise FileNotFoundError(f"Config file not found: {config_path}")
        
        print(f"Loading configuration from: {config_path}")
        
        # Load based on file extension
        if config_path.suffix in ['.yaml', '.yml']:
            self.config = self._load_yaml(config_path)
        elif config_path.suffix == '.json':
            self.config = self._load_json(config_path)
        else:
            raise ValueError(f"Unsupported config format: {config_path.suffix}")
        
        # Merge with defaults
        self.config = self._merge_defaults(self.config)
        
        # Validate
        self.validate()
        
        print("✓ Configuration loaded successfully")
        return self.config
    
    def _load_yaml(self, path: Path) -> Dict[str, Any]:
        """Load YAML configuration"""
        try:
            import yaml
            with open(path, 'r', encoding='utf-8') as f:
                return yaml.safe_load(f) or {}
        except ImportError:
            print("⚠ PyYAML not installed, trying JSON fallback...")
            # Try JSON format with .yaml extension
            return self._load_json(path)
        except Exception as e:
            raise ValueError(f"Failed to load YAML: {e}")
    
    def _load_json(self, path: Path) -> Dict[str, Any]:
        """Load JSON configuration"""
        try:
            with open(path, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception as e:
            raise ValueError(f"Failed to load JSON: {e}")
    
    def validate(self) -> bool:
        """
        Validate configuration
        
        Returns:
            True if valid
            
        Raises:
            ValueError: If configuration is invalid
        """
        # Check required top-level keys
        required_keys = ['engine', 'cameras']
        for key in required_keys:
            if key not in self.config:
                raise ValueError(f"Missing required config key: '{key}'")
        
        # Validate cameras
        cameras = self.config.get('cameras', [])
        if not isinstance(cameras, list):
            raise ValueError("'cameras' must be a list")
        
        if len(cameras) == 0:
            print("⚠ Warning: No cameras configured")
        
        for i, camera in enumerate(cameras):
            self._validate_camera(camera, i)
        
        # Validate outputs
        outputs = self.config.get('outputs', [])
        if not isinstance(outputs, list):
            raise ValueError("'outputs' must be a list")
        
        for i, output in enumerate(outputs):
            self._validate_output(output, i)
        
        print("✓ Configuration validated")
        return True
    
    def _validate_camera(self, camera: Dict[str, Any], index: int):
        """Validate single camera configuration"""
        required = ['id', 'source']
        for key in required:
            if key not in camera:
                raise ValueError(f"Camera {index}: missing required key '{key}'")
        
        # Check detection config
        if 'detection' in camera:
            det = camera['detection']
            if 'model' not in det:
                raise ValueError(f"Camera {camera['id']}: missing 'model' in detection config")
            
            # Check if model file exists
            model_path = Path(det['model'])
            if not model_path.exists():
                print(f"⚠ Warning: Model file not found: {model_path}")
    
    def _validate_output(self, output: Dict[str, Any], index: int):
        """Validate single output configuration"""
        if 'type' not in output:
            raise ValueError(f"Output {index}: missing required key 'type'")
        
        # Type-specific validation
        output_type = output['type']
        
        if output_type == 'google_sheets':
            required = ['credentials', 'sheet_id']
            for key in required:
                if key not in output.get('config', {}):
                    raise ValueError(f"Output {index} (google_sheets): missing '{key}' in config")
        
        elif output_type == 'telegram':
            required = ['bot_token', 'chat_id']
            for key in required:
                if key not in output.get('config', {}):
                    raise ValueError(f"Output {index} (telegram): missing '{key}' in config")
        
        elif output_type == 'webhook':
            if 'url' not in output.get('config', {}):
                raise ValueError(f"Output {index} (webhook): missing 'url' in config")
    
    def _merge_defaults(self, config: Dict[str, Any]) -> Dict[str, Any]:
        """Merge configuration with defaults"""
        merged = copy.deepcopy(self._defaults)
        
        def deep_merge(base, override):
            """Recursively merge override into base"""
            for key, value in override.items():
                if key in base and isinstance(base[key], dict) and isinstance(value, dict):
                    deep_merge(base[key], value)
                else:
                    base[key] = value
        
        deep_merge(merged, config)
        return merged
    
    def _get_defaults(self) -> Dict[str, Any]:
        """Get default configuration"""
        return {
            'engine': {
                'name': 'CCTV Detection Engine',
                'max_cameras': 10,
                'log_level': 'INFO'
            },
            'cameras': [],
            'outputs': [],
            'server': {
                'host': '0.0.0.0',
                'port': 8080,
                'api_enabled': True,
                'streaming_enabled': True
            }
        }
    
    def get(self, key: str, default: Any = None) -> Any:
        """
        Get configuration value by key (supports dot notation)
        
        Args:
            key: Configuration key (e.g., 'engine.name' or 'cameras')
            default: Default value if key not found
            
        Returns:
            Configuration value
        """
        keys = key.split('.')
        value = self.config
        
        for k in keys:
            if isinstance(value, dict) and k in value:
                value = value[k]
            else:
                return default
        
        return value
    
    def get_camera_config(self, camera_id: str) -> Optional[Dict[str, Any]]:
        """
        Get configuration for specific camera
        
        Args:
            camera_id: Camera ID
            
        Returns:
            Camera configuration dict or None if not found
        """
        cameras = self.config.get('cameras', [])
        for camera in cameras:
            if camera.get('id') == camera_id:
                return camera
        return None
    
    def get_all_cameras(self) -> List[Dict[str, Any]]:
        """Get list of all camera configurations"""
        return self.config.get('cameras', [])
    
    def get_enabled_cameras(self) -> List[Dict[str, Any]]:
        """Get list of enabled camera configurations"""
        cameras = self.config.get('cameras', [])
        return [cam for cam in cameras if cam.get('enabled', True)]
    
    def get_outputs(self) -> List[Dict[str, Any]]:
        """Get list of all output configurations"""
        return self.config.get('outputs', [])
    
    def get_enabled_outputs(self) -> List[Dict[str, Any]]:
        """Get list of enabled output configurations"""
        outputs = self.config.get('outputs', [])
        return [out for out in outputs if out.get('enabled', True)]
    
    def get_server_config(self) -> Dict[str, Any]:
        """Get server configuration"""
        return self.config.get('server', self._defaults['server'])
    
    def save(self, output_path: Optional[str] = None):
        """
        Save current configuration to file
        
        Args:
            output_path: Path to save config (default: use original path)
        """
        path = Path(output_path) if output_path else Path(self.config_path)
        
        if path.suffix in ['.yaml', '.yml']:
            self._save_yaml(path)
        elif path.suffix == '.json':
            self._save_json(path)
        else:
            raise ValueError(f"Unsupported config format: {path.suffix}")
        
        print(f"✓ Configuration saved to: {path}")
    
    def _save_yaml(self, path: Path):
        """Save as YAML"""
        try:
            import yaml
            with open(path, 'w', encoding='utf-8') as f:
                yaml.dump(self.config, f, default_flow_style=False, sort_keys=False)
        except ImportError:
            print("⚠ PyYAML not installed, saving as JSON...")
            json_path = path.with_suffix('.json')
            self._save_json(json_path)
    
    def _save_json(self, path: Path):
        """Save as JSON"""
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(self.config, f, indent=2, ensure_ascii=False)
    
    def to_dict(self) -> Dict[str, Any]:
        """Get configuration as dictionary"""
        return copy.deepcopy(self.config)
    
    def __repr__(self):
        cameras_count = len(self.config.get('cameras', []))
        outputs_count = len(self.config.get('outputs', []))
        return f"ConfigManager(cameras={cameras_count}, outputs={outputs_count})"


def create_example_config(output_path: str = "engine_config.yaml"):
    """
    Create an example configuration file
    
    Args:
        output_path: Path for example config file
    """
    example_config = {
        'engine': {
            'name': 'Warehouse Detection System',
            'max_cameras': 10,
            'log_level': 'INFO'
        },
        'cameras': [
            {
                'id': 'cctv_loading',
                'name': 'Loading Bay Camera',
                'source': 'rtsp://username:password@192.168.1.100:554/stream',
                'enabled': True,
                'detection': {
                    'model': './models/yolov8n.engine',
                    'confidence': 0.36,
                    'iou': 0.33,
                    'classes': [0],
                    'device': '0',
                    'tracker': 'bytetrack'
                },
                'counting': {
                    'zones': [
                        {
                            'type': 'line',
                            'label': 'loading',
                            'points': [[100, 300], [1820, 300]],
                            'direction': 'left_to_right'
                        },
                        {
                            'type': 'line',
                            'label': 'rehab',
                            'points': [[100, 300], [1820, 300]],
                            'direction': 'right_to_left'
                        }
                    ]
                },
                'streaming': {
                    'enabled': True,
                    'resolution': [960, 540],
                    'fps': 15,
                    'quality': 65
                },
                'stream_config': {
                    'buffer_size': 1,
                    'frame_skip': 2,
                    'reconnect_delay': 2,
                    'transport': 'tcp'
                }
            }
        ],
        'outputs': [
            {
                'type': 'console',
                'enabled': True,
                'config': {}
            },
            {
                'type': 'file_log',
                'enabled': True,
                'config': {
                    'log_file': 'detection_events.log'
                }
            },
            {
                'type': 'google_sheets',
                'enabled': False,
                'config': {
                    'credentials': './credentials.json',
                    'sheet_id': 'YOUR_SHEET_ID_HERE',
                    'worksheet': 'Sheet1'
                }
            },
            {
                'type': 'telegram',
                'enabled': False,
                'config': {
                    'bot_token': 'YOUR_BOT_TOKEN',
                    'chat_id': 'YOUR_CHAT_ID',
                    'notify_events': ['status_change', 'count_update']
                }
            },
            {
                'type': 'webhook',
                'enabled': False,
                'config': {
                    'url': 'https://your-server.com/webhook',
                    'method': 'POST',
                    'headers': {
                        'Authorization': 'Bearer YOUR_TOKEN'
                    },
                    'timeout': 5
                }
            }
        ],
        'server': {
            'host': '0.0.0.0',
            'port': 8080,
            'api_enabled': True,
            'streaming_enabled': True
        }
    }
    
    # Save config
    path = Path(output_path)
    if path.suffix in ['.yaml', '.yml']:
        try:
            import yaml
            with open(path, 'w', encoding='utf-8') as f:
                yaml.dump(example_config, f, default_flow_style=False, sort_keys=False)
        except ImportError:
            print("⚠ PyYAML not installed, saving as JSON...")
            path = path.with_suffix('.json')
            with open(path, 'w', encoding='utf-8') as f:
                json.dump(example_config, f, indent=2, ensure_ascii=False)
    else:
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(example_config, f, indent=2, ensure_ascii=False)
    
    print(f"✓ Example configuration created: {path}")
    return path


if __name__ == '__main__':
    # Generate example config
    create_example_config()
