import time
import os
import subprocess
from watchdog.observers import Observer
from watchdog.events import FileSystemEventHandler

# --- CONFIGURATION ---
PYTHON_EXE = r"C:\Users\svchd\miniconda3\envs\sync_env\python.exe"
SCRIPTS_DIR = r"C:\Users\svchd\Development\scorecard\scripts"

# =================== MODIFICATION START ===================
# We will explicitly normalize the paths to prevent lookup errors
# (e.g., C:/path vs C:\path)

FOLDERS_TO_WATCH_RAW = {
    r"C:\Users\svchd\OneDrive - Loves\Attachments\Calabrio\WFM": os.path.join(SCRIPTS_DIR, "wfm_sync.py"),
    r"C:\Users\svchd\OneDrive - Loves\Attachments\Calabrio\QA": os.path.join(SCRIPTS_DIR, "quality_sync.py"),
    r"C:\Users\svchd\OneDrive - Loves\Attachments\People_CC": os.path.join(SCRIPTS_DIR, "people_cc_sync.py"),
    r"C:\Users\svchd\OneDrive - Loves\Attachments\Webex": os.path.join(SCRIPTS_DIR, "webex_sync.py")
}

# Create the final dictionary with normalized paths as keys
FOLDERS_TO_WATCH = {os.path.normpath(k): v for k, v in FOLDERS_TO_WATCH_RAW.items()}
# =================== MODIFICATION END =====================

# --- END CONFIGURATION ---

class MyHandler(FileSystemEventHandler):
    def on_created(self, event):
        # Ignore directories and temporary files
        if event.is_directory or event.src_path.endswith(('.tmp', '.TMP')):
            return

        print(f"[{time.asctime()}] New file detected: {event.src_path}. Waiting 10 seconds...")
        time.sleep(10)
        
        # =================== MODIFICATION START ===================
        # Normalize the path of the detected file's folder before looking it up
        folder = os.path.normpath(os.path.dirname(event.src_path))
        # =================== MODIFICATION END =====================

        if folder in FOLDERS_TO_WATCH:
            script_to_run = FOLDERS_TO_WATCH[folder]
            file_path = event.src_path
            print(f"--- Running script: {os.path.basename(script_to_run)} for file: {file_path} ---")
            try:
                subprocess.run(
                    [PYTHON_EXE, script_to_run, file_path], 
                    check=True, 
                    stdin=subprocess.DEVNULL # Keep the anti-freezing fix
                )
                print(f"--- Finished script: {os.path.basename(script_to_run)} ---")
            except subprocess.CalledProcessError as e:
                print(f"!!! ERROR running {script_to_run}: {e} !!!")
        else:
            # Added this to help debug if a folder is still not found
            print(f"--- FOLDER NOT IN WATCH LIST: {folder} ---")


if __name__ == "__main__":
    print("Starting folder watcher...")
    observers = []
    
    # We must use the keys from the *final* normalized dictionary to start the observers
    for folder in FOLDERS_TO_WATCH.keys():
        event_handler = MyHandler()
        observer = Observer()
        observer.schedule(event_handler, folder, recursive=False)
        observer.start()
        observers.append(observer)
        print(f" - Watching folder: {folder}")
    
    print("\nWatcher is now running. Press Ctrl+C to stop.")
    try:
        while True:
            time.sleep(5)
    except KeyboardInterrupt:
        for o in observers:
            o.stop()
    for o in observers:
        o.join()
    print("Folder watcher stopped.")