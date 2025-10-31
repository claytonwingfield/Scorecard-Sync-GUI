import json
import os
import sys # <--- ADD SYS

def safe_print(message): # <--- ADD THIS FUNCTION
    """
    A print function that won't crash if sys.stdout is None.
    This is common in detached threads or pythonw.exe processes.
    """
    try:
        if sys.stdout:
            sys.stdout.write(str(message) + "\n")
            sys.stdout.flush()
    except Exception:
        pass

class ConfigManager:
    """Manages the application configuration loaded from a JSON file."""
    
    def __init__(self, filename="config.json"):
        # --- MODIFICATION START: Build absolute path to config file ---
        # Get the directory where THIS config_manager.py file is located
        script_dir = os.path.dirname(os.path.abspath(__file__)) 
        # Join that directory path with the filename
        self.filepath = os.path.join(script_dir, filename) 
        # --- MODIFICATION END ---
        
        self.filename = filename # Keep original filename for messages if needed
        self.config = self._load_config()

    def _load_config(self):
        """Loads configuration from the JSON file using the absolute path."""
        # --- MODIFICATION: Use self.filepath for checking existence ---
        if not os.path.exists(self.filepath): 
            safe_print(f"ERROR: Config file '{self.filepath}' not found. Using default structure.") # <--- USE safe_print
            
            # --- Default fallback structure ---
            return {
                "STRAPI_BASE_URL": "", 
                "STRAPI_API_TOKEN": "",
                "VERIFY_SSL": False,
                "SMTP_SERVER": "",
                "SMTP_PORT": 587,
                "SMTP_USER": "",
                "SMTP_PASSWORD": "",
                "EMAIL_RECIPIENT": "",
                "FOLDERS_TO_WATCH": {
                    # Keep your specific default paths if desired
                    r"C:\Users\svchd\OneDrive - Loves\Attachments\Calabrio\WFM": "wfm_sync",
                    r"C:\Users\svchd\OneDrive - Loves\Attachments\Calabrio\QA": "quality_sync",
                    r"C:\Users\svchd\OneDrive - Loves\Attachments\People_CC": "people_cc_sync",
                    r"C:\Users\svchd\OneDrive - Loves\Attachments\Webex": "webex_sync"
                }
            }
        
        # --- MODIFICATION: Use self.filepath for opening ---
        try:
            with open(self.filepath, 'r') as f:
                return json.load(f)
        except json.JSONDecodeError as e:
            safe_print(f"ERROR: Could not parse config file '{self.filepath}'. Invalid JSON: {e}") # <--- USE safe_print
            raise # Re-raise the error to stop execution if config is critical
        except Exception as e:
            safe_print(f"ERROR: An unexpected error occurred while loading '{self.filepath}': {e}") # <--- USE safe_print
            raise # Re-raise for clarity


    def save_config(self):
        """Saves the current configuration object back to the JSON file."""
        try:
            # --- MODIFICATION: Use self.filepath for saving ---
            with open(self.filepath, 'w') as f: 
                json.dump(self.config, f, indent=4)
            safe_print("Configuration saved successfully.") # <--- USE safe_print
            return True
        except Exception as e:
            safe_print(f"Error saving configuration to '{self.filepath}': {e}") # <--- USE safe_print
            return False

    def get(self, key):
        """Retrieves a configuration value by key."""
        return self.config.get(key)

    def set(self, key, value):
        """Sets a configuration value by key."""
        self.config[key] = value