import tkinter as tk
from tkinter import ttk, filedialog
import threading
import queue
import time
import os
import sys           # Added: Needed for sys.stdout redirection
import requests      # Added: Needed for the run_delete_all_entries utility
import json          # Added: Needed for displaying config/folders
import smtplib       # Added: For completeness, though email logic is mostly in sync_logic.py

# Import project-specific classes and functions
from config_manager import ConfigManager
from sync_logic import run_sync_by_name, SYNC_FUNCTION_MAP 

from watchdog.observers import Observer
from watchdog.events import FileSystemEventHandler

# --- 1. Thread-Safe Print/Logging Utility ---
class PrintRedirector:
    """Redirects all stdout (print statements) to a queue for the GUI thread."""
    def __init__(self, log_queue):
        self.log_queue = log_queue
        # Store original stdout to allow console logging as well
        self.original_stdout = sys.stdout

    def write(self, text):
        # Filter out empty strings and single newlines
        if text.strip():
            # Send the print output to the queue for the GUI to process
            self.log_queue.put(f"[{time.strftime('%H:%M:%S')}] {text.strip()}")
        # Still write to the original stdout (console) for debugging purposes
        self.original_stdout.write(text)

    def flush(self):
        pass

# --- 2. The Watcher Handler Class ---
class SyncFileHandler(FileSystemEventHandler):
    """Custom handler for watchdog events, calling sync functions in a thread."""
    
    def __init__(self, config_manager, log_queue):
        self.config = config_manager.config
        self.log_queue = log_queue
        
        # Normalize paths for robust lookup
        FOLDERS_TO_WATCH_RAW = self.config.get("FOLDERS_TO_WATCH", {})
        self.folders_to_script = {os.path.normpath(k): v for k, v in FOLDERS_TO_WATCH_RAW.items()}

    def on_created(self, event):
        if event.is_directory or event.src_path.endswith(('.tmp', '.TMP')):
            return

        self.log_queue.put(f"[{time.strftime('%H:%M:%S')}] 🔔 File detected: {os.path.basename(event.src_path)}. Waiting 10s...")
        time.sleep(10)
        
        folder = os.path.normpath(os.path.dirname(event.src_path))
        file_path = event.src_path
        
        script_key = self.folders_to_script.get(folder)
        
        if script_key:
            self.log_queue.put(f"[{time.strftime('%H:%M:%S')}] --- Triggering {script_key} sync for {os.path.basename(file_path)} ---")
            
            # Start the sync function in a new thread
            threading.Thread(
                target=self.execute_sync, 
                args=(script_key, file_path)
            ).start()
        else:
            self.log_queue.put(f"[{time.strftime('%H:%M:%S')}] --- FOLDER NOT IN WATCH LIST: {folder} ---")

    def execute_sync(self, sync_name, file_path):
        """Sets up stdout redirection and calls the consolidated sync function."""
        # Temporarily redirect stdout for this thread
        sys.stdout = PrintRedirector(self.log_queue)
        
        try:
            # Call the public API function from sync_logic.py
            run_sync_by_name(sync_name, file_path)
            
        except Exception as e:
            self.log_queue.put(f"[{time.strftime('%H:%M:%S')}] CRITICAL ERROR in {sync_name} thread: {e}")
            
        finally:
            # Restore original stdout
            sys.stdout = sys.stdout.original_stdout
            
# --- 3. Simple Utility for Delete All Entries (must be defined globally for threading) ---
def run_delete_all_entries(config, log_queue):
    """Fetches staff entries. Deletion logic is commented out for safety."""
    STRAPI_API_TOKEN = config.get("STRAPI_API_TOKEN")
    VERIFY_SSL = config.get("VERIFY_SSL")
    
    log_queue.put(f"[{time.strftime('%H:%M:%S')}] ▶️ Starting Strapi Staffs Fetch Utility...")
    
    # Use the base URL, strip /api, and append the endpoint
    base_url_only = config.get('STRAPI_BASE_URL').rsplit('/', 1)[0]
    URL_TO_FETCH = f"{base_url_only}/staffs?pagination[pageSize]=1000"
    headers = {"Authorization": f"Bearer {STRAPI_API_TOKEN}"}
    
    # Redirect print() statements within this utility function
    sys.stdout = PrintRedirector(log_queue)
    try:
        response = requests.get(URL_TO_FETCH, headers=headers, verify=VERIFY_SSL)
        response.raise_for_status()
        
        data = response.json().get("data", [])
        log_queue.put(f"[{time.strftime('%H:%M:%S')}] ✅ Successfully fetched {len(data)} staff entries.")
        log_queue.put(f"[{time.strftime('%H:%M:%S')}] NOTE: Deletion logic is currently commented out for safety.")
        
    except Exception as e:
        log_queue.put(f"[{time.strftime('%H:%M:%S')}] ❌ Utility FAILED: {e}")
    finally:
        sys.stdout = sys.stdout.original_stdout

# --- 4. The Main Application Class ---
class SyncApp(tk.Tk):

    def __init__(self):
        super().__init__()
        self.title("Strapi Scorecard Sync Utility")
        self.geometry("800x600")
        
        # --- ICON FIX START ---
        # The absolute path to your icon file is used here.
        ICON_PATH = r"C:\Users\svchd\Development\scorecard\scripts\assets\favicon.ico"
        
        try:
            # Note: Tkinter's iconbitmap works best with the .ico format on Windows.
            self.iconbitmap(ICON_PATH)
        except tk.TclError as e:
            # This block handles the error if the icon file isn't found or is the wrong format.
            print(f"Warning: Could not load window icon from '{ICON_PATH}'. Error: {e}") 
        # --- ICON FIX END ---

        self.config_manager = ConfigManager()
        
        self.config_manager = ConfigManager()
        self.log_queue = queue.Queue()
        self.watcher_observer = None
        self.watcher_running = False
        
        # Create a style object for a slightly modern look
        style = ttk.Style(self)
        style.theme_use('vista') 

        self.create_widgets() # This line now points to the method defined below
        
        # Start the thread-safe log processing loop
        self.after(100, self.process_log_queue)
        
        # Ensure watcher is stopped on closing the app
        self.protocol("WM_DELETE_WINDOW", self.on_closing)


    # ======================================================================
    # 👇 CORE UI LAYOUT METHODS 👇
    # ======================================================================

    def create_widgets(self):
        """Creates the main notebook (tabs) and calls setup for each tab."""
        
        # Create Notebook (Tabs)
        notebook = ttk.Notebook(self)
        notebook.pack(pady=10, padx=10, expand=True, fill="both")

        # Create Frames for Tabs
        self.watcher_frame = ttk.Frame(notebook)
        self.manual_frame = ttk.Frame(notebook)
        self.config_frame = ttk.Frame(notebook)
        
        notebook.add(self.watcher_frame, text="Watcher Control & Log")
        notebook.add(self.manual_frame, text="Manual Sync & Utilities")
        notebook.add(self.config_frame, text="Configuration")

        # Populate Frames
        self.setup_config_tab(self.config_frame)
        self.setup_watcher_tab(self.watcher_frame)
        self.setup_manual_tab(self.manual_frame)


    def setup_config_tab(self, frame):
        """Creates the configuration tab widgets."""
        
        tk.Label(frame, text="Configuration Settings", font=('Arial', 14, 'bold')).pack(pady=10)
        
        # Frame for main API settings
        api_frame = ttk.LabelFrame(frame, text="API & SSL Settings")
        api_frame.pack(padx=20, pady=5, fill='x')

        self.config_entries = {}
        
        config_items = [
            ("STRAPI_BASE_URL", "Strapi Base URL:", ""),
            ("STRAPI_API_TOKEN", "Strapi API Token:", ""),
            ("EMAIL_RECIPIENT", "Alert Recipient Email:", "")
        ]

        for i, (key, label, placeholder) in enumerate(config_items):
            row_frame = ttk.Frame(api_frame)
            row_frame.pack(fill='x', padx=5, pady=2)
            
            ttk.Label(row_frame, text=label, width=25).pack(side='left')
            entry = ttk.Entry(row_frame, width=60)
            entry.insert(0, str(self.config_manager.get(key)))
            entry.pack(side='left', expand=True, fill='x')
            self.config_entries[key] = entry

        # SSL Checkbox
        ssl_frame = ttk.Frame(api_frame)
        ssl_frame.pack(fill='x', padx=5, pady=5)
        self.ssl_var = tk.BooleanVar(value=self.config_manager.get("VERIFY_SSL"))
        ttk.Checkbutton(ssl_frame, text="Verify SSL (Untick for proxy bypass)", variable=self.ssl_var).pack(side='left')

        # Save Button
        ttk.Button(frame, text="Save Configuration", command=self.save_config).pack(pady=10)
        
        # Display folder paths 
        folder_frame = ttk.LabelFrame(frame, text="Monitored Folders (Read Only)")
        folder_frame.pack(padx=20, pady=5, fill='x', expand=True)
        
        folder_text = tk.Text(folder_frame, height=5, wrap='word')
        # Use json to format the folders dictionary cleanly
        folder_text.insert(tk.END, json.dumps(self.config_manager.get("FOLDERS_TO_WATCH"), indent=2))
        folder_text.config(state=tk.DISABLED)
        folder_text.pack(fill='both', expand=True, padx=5, pady=5)


    def setup_watcher_tab(self, frame):
        """Creates the watcher control and log display tab widgets."""
        # Control Buttons
        control_frame = ttk.Frame(frame)
        control_frame.pack(fill='x', pady=10, padx=10)
        
        self.status_label = ttk.Label(control_frame, text="Watcher Status: STOPPED", foreground="red", font=('Arial', 12, 'bold'))
        self.status_label.pack(side='left', padx=10)
        
        self.start_button = ttk.Button(control_frame, text="Start Watcher", command=self.start_watcher)
        self.start_button.pack(side='left', padx=5)
        
        self.stop_button = ttk.Button(control_frame, text="Stop Watcher", command=self.stop_watcher, state=tk.DISABLED)
        self.stop_button.pack(side='left', padx=5)
        
        # Log Display
        log_frame = ttk.LabelFrame(frame, text="Activity Log")
        log_frame.pack(fill='both', expand=True, padx=10, pady=5)

        scrollbar = ttk.Scrollbar(log_frame)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        self.log_text = tk.Text(log_frame, wrap='word', height=20, yscrollcommand=scrollbar.set)
        self.log_text.pack(fill='both', expand=True)
        scrollbar.config(command=self.log_text.yview)


    def setup_manual_tab(self, frame):
        """Creates the manual sync and utility tab widgets."""
        tk.Label(frame, text="Manual Sync and Utilities", font=('Arial', 14, 'bold')).pack(pady=10)
        
        # Manual Syncs
        sync_frame = ttk.LabelFrame(frame, text="Run Single Sync")
        sync_frame.pack(padx=20, pady=5, fill='x')

        ttk.Button(sync_frame, text="Run WFM Sync", command=lambda: self.select_and_run_sync('wfm_sync', "PDF files", "*.pdf")).pack(fill='x', padx=10, pady=5)
        ttk.Button(sync_frame, text="Run Quality Sync", command=lambda: self.select_and_run_sync('quality_sync', "PDF files", "*.pdf")).pack(fill='x', padx=10, pady=5)
        ttk.Button(sync_frame, text="Run People CC Sync", command=lambda: self.select_and_run_sync('people_cc_sync', "CSV files", "*.csv")).pack(fill='x', padx=10, pady=5)
        ttk.Button(sync_frame, text="Run Webex Sync", command=lambda: self.select_and_run_sync('webex_sync', "CSV files", "*.csv")).pack(fill='x', padx=10, pady=5)
        
        # Utilities
        util_frame = ttk.LabelFrame(frame, text="Utility Operations")
        util_frame.pack(padx=20, pady=10, fill='x')
        
        ttk.Button(util_frame, text="Run Staff Entry Fetch/Delete Utility", command=lambda: self.run_utility('delete_all_entries')).pack(fill='x', padx=10, pady=5)

    # ======================================================================
    # 👇 CORE LOGIC AND THREADING METHODS 👇
    # ======================================================================

    def _run_watcher(self):
        """The actual target function for the watchdog observer thread."""
        try:
            self.watcher_observer.start()
            while self.watcher_running:
                time.sleep(1)
        except Exception as e:
            self.log_queue.put(f"[{time.strftime('%H:%M:%S')}] CRITICAL WATCHER ERROR: {e}")
        finally:
            if self.watcher_observer and self.watcher_observer.is_alive():
                 self.watcher_observer.stop()
            if self.watcher_observer:
                 self.watcher_observer.join()

            # Update GUI status (must be done in the main thread using process_log_queue)
            self.watcher_running = False
            self.log_queue.put("🛑 Folder watcher service stopped.")
            self.log_queue.put("STATUS_UPDATE: STOPPED") # Special message to update the status label


    def start_watcher(self):
        """Initializes and starts the watchdog observer in a separate thread."""
        if self.watcher_running:
            self.log_queue.put("⚠️ Watcher is already running.")
            return

        # Reload config to get latest paths and settings
        self.config_manager._load_config() 
        watch_config = self.config_manager.get("FOLDERS_TO_WATCH")
        
        if not watch_config:
            self.log_queue.put("❌ Cannot start: FOLDERS_TO_WATCH is empty in config.")
            return

        self.watcher_observer = Observer()
        event_handler = SyncFileHandler(self.config_manager, self.log_queue) 
        
        for folder in watch_config.keys():
            # --- START FIX: Normalize the path for robust checking and scheduling ---
            normalized_folder = os.path.normpath(folder)
            
            if os.path.isdir(normalized_folder):
                # Use the normalized path for scheduling
                self.watcher_observer.schedule(event_handler, normalized_folder, recursive=False)
                self.log_queue.put(f" - Scheduled watch for: {normalized_folder}")
            else:
                # Use the normalized path for the warning message
                self.log_queue.put(f"⚠️ Warning: Folder does not exist and was skipped: {normalized_folder}")
            # --- END FIX ---


        self.watcher_thread = threading.Thread(target=self._run_watcher, daemon=True)
        self.watcher_thread.start()
        
        self.watcher_running = True
        self.status_label.config(text="Watcher Status: RUNNING", foreground="green")
        self.start_button.config(state=tk.DISABLED)
        self.stop_button.config(state=tk.NORMAL)
        self.log_queue.put("▶️ Folder watcher service started.")

    def stop_watcher(self):
        """Stops the watchdog observer."""
        if self.watcher_observer and self.watcher_observer.is_alive():
            self.watcher_observer.stop()
            # The _run_watcher thread will handle the join and final status update

    def save_config(self):
        """Saves current values from GUI to config manager."""
        for key, entry in self.config_entries.items():
            self.config_manager.set(key, entry.get())
        
        self.config_manager.set("VERIFY_SSL", self.ssl_var.get())
        
        if self.config_manager.save_config():
            self.log_queue.put("✅ Configuration saved successfully. Restart watcher to apply changes.")
        else:
            self.log_queue.put("❌ Failed to save configuration.")

    def select_and_run_sync(self, sync_key, file_type_name, file_extension):
        """Prompts user for a file and runs the corresponding sync function in a thread."""
        file_path = filedialog.askopenfilename(
            title=f"Select {file_type_name} file for {sync_key}",
            filetypes=((file_type_name, file_extension), ("All files", "*.*"))
        )
        
        if file_path:
            self.log_queue.put(f"Starting manual sync for {sync_key} with file: {os.path.basename(file_path)}")
            
            if sync_key in SYNC_FUNCTION_MAP:
                threading.Thread(
                    target=self.run_sync_with_redirect, 
                    args=(sync_key, file_path)
                ).start()
            else:
                self.log_queue.put(f"ERROR: Unknown sync key '{sync_key}'.")

    def run_sync_with_redirect(self, sync_name, file_path):
        """Wrapper to redirect stdout for a manual sync execution."""
        sys.stdout = PrintRedirector(self.log_queue)
        try:
            run_sync_by_name(sync_name, file_path)
        finally:
            sys.stdout = sys.stdout.original_stdout

    def run_utility(self, utility_key):
        """Runs a utility function in a separate thread."""
        if utility_key == 'delete_all_entries':
             threading.Thread(
                target=run_delete_all_entries, 
                args=(self.config_manager.config, self.log_queue)
            ).start()
        else:
            self.log_queue.put(f"ERROR: Unknown utility key '{utility_key}'.")


    def process_log_queue(self):
        """Checks the queue and updates the GUI log box, handling special status messages."""
        while not self.log_queue.empty():
            message = self.log_queue.get_nowait()
            
            # Check for special status update message
            if message == "STATUS_UPDATE: STOPPED":
                self.status_label.config(text="Watcher Status: STOPPED", foreground="red")
                self.start_button.config(state=tk.NORMAL)
                self.stop_button.config(state=tk.DISABLED)
                continue

            self.log_text.insert(tk.END, message + "\n")
            self.log_text.see(tk.END) # Scroll to the bottom
            self.log_queue.task_done()
        
        # Schedule the next check after 100ms
        self.after(100, self.process_log_queue)

    def on_closing(self):
        """Called when the user clicks the close button."""
        self.log_queue.put("Shutting down application...")
        if self.watcher_running:
            self.stop_watcher()
        self.destroy()

# ======================================================================
# 👇 APPLICATION ENTRY POINT 👇
# ======================================================================

if __name__ == "__main__":
    app = SyncApp()
    app.mainloop()