@echo off
ECHO Activating Conda Environment...

:: Activate the conda environment
CALL C:\Users\svchd\miniconda3\Scripts\activate.bat C:\Users\svchd\miniconda3\envs\sync_env

ECHO Starting Python watcher script...

:: Run the python watcher script directly
"C:\Users\svchd\miniconda3\envs\sync_env\python.exe" "C:\Users\svchd\Development\scorecard\scripts\folder_watcher.py"

ECHO Script finished or failed. Pausing to show output.
pause