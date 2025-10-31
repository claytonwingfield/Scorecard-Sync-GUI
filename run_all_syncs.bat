@echo off

:: Define the full path for the log file
SET LOGFILE="C:\Users\svchd\Development\scorecard\scripts\sync_log.log"

:: This block redirects all output (ECHO, print, and errors) into the log file
>> %LOGFILE% 2>&1 (
    ECHO ====================================================================
    ECHO Starting sync process at %DATE% %TIME%
    ECHO ====================================================================
    ECHO.

    :: Activate the conda environment
    CALL C:\Users\svchd\miniconda3\Scripts\activate.bat C:\Users\svchd\miniconda3\envs\sync_env

    :: Run each python script one by one
    ECHO --- Running People CC Sync ---
    python "C:\Users\svchd\Development\scorecard\scripts\people_cc_sync.py"
    ECHO.

    ECHO --- Running WFM Sync ---
    python "C:\Users\svchd\Development\scorecard\scripts\wfm_sync.py"
    ECHO.

    ECHO --- Running Quality Sync ---
    python "C:\Users\svchd\Development\scorecard\scripts\quality_sync.py"
    ECHO.

    ECHO --- Running Webex Sync ---
    python "C:\Users\svchd\Development\scorecard\scripts\webex_sync.py"
    ECHO.

    ECHO Sync process finished at %DATE% %TIME%
    ECHO ====================================================================
    ECHO.
)