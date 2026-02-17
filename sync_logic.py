# ==============================================================================
# Master Data Synchronization Logic (sync_logic.py)
#
# This script consolidates synchronization logic for People_CC, Quality, Webex,
# and WFM data. All configurations (API keys, file paths, email settings) are
# loaded dynamically using ConfigManager from config_manager.py.
#
# UPDATED (2026-02-17):
#   - Adds unmistakable build/file/function logging stamps so you can verify
#     which sync_logic.py is actually loaded and which WFM function is running.
#   - Introduces API_BASE that auto-appends /api when missing.
#   - WFM: stores adherence as BIGINT scaled 16 decimals:
#       0.9271205139853332 -> "9271205139853332"
#   - WFM: Strapi v5 update uses documentId (falls back to id if missing)
#   - WFM: updates ALL duplicates found for (date + email)
#   - Fix: send_staff_not_found_email now supports EMPID lists too (history sync)
# ==============================================================================

import os
import csv
import datetime
import sys
import requests
import json
import smtplib
import traceback
import time
import re
from email.message import EmailMessage
import pdfplumber

# ---------------------------
# Build / provenance logging
# ---------------------------
SYNC_LOGIC_BUILD = "2026-02-17_1334_WFM_BIGINT_V5_DOCID_LOGS"

def _boot_log(msg: str):
    """Early logging before safe_print exists."""
    try:
        print(msg)
    except Exception:
        pass

_boot_log(f"✅ sync_logic.py LOADED | build={SYNC_LOGIC_BUILD} | file={__file__}")

# --- Import the ConfigManager class ---
try:
    from config_manager import ConfigManager
except ImportError:
    _boot_log("FATAL ERROR: Could not import ConfigManager. Please ensure config_manager.py is in the script directory.")
    sys.exit(1)

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
os.chdir(SCRIPT_DIR)

CONFIG = ConfigManager()

STRAPI_BASE_URL = CONFIG.get("STRAPI_BASE_URL")
STRAPI_API_TOKEN = CONFIG.get("STRAPI_API_TOKEN")
VERIFY_SSL = CONFIG.get("VERIFY_SSL")
SMTP_SERVER = CONFIG.get("SMTP_SERVER")
SMTP_PORT = CONFIG.get("SMTP_PORT")
SMTP_USER = CONFIG.get("SMTP_USER")
SMTP_PASSWORD = CONFIG.get("SMTP_PASSWORD")
EMAIL_RECIPIENT = CONFIG.get("EMAIL_RECIPIENT")
FOLDERS_TO_WATCH = CONFIG.get("FOLDERS_TO_WATCH")

# ------------------------------------------------------------------------------
# API_BASE
# - Strapi v4 commonly uses /api, Strapi v5 projects often still expose /api.
# - If STRAPI_BASE_URL already ends with /api, we keep it.
# ------------------------------------------------------------------------------
def _compute_api_base(base: str) -> str:
    if not base:
        return base
    b = base.rstrip("/")
    if b.endswith("/api"):
        return b
    return b + "/api"

API_BASE = _compute_api_base(STRAPI_BASE_URL)
_boot_log(f"🔎 STRAPI_BASE_URL={STRAPI_BASE_URL!r} | API_BASE={API_BASE!r} | build={SYNC_LOGIC_BUILD}")

# --- People_CC Mapping (Specific) ---
PEOPLE_CC_COLUMN_MAPPING = {
    "Manager": "teamname",
    "DisplayName": "agentname",
    "EmailAddress": "email",
    "Department": "department",
    "Description": "jobtitle",
    "EmployeeID": "employee_id"
}

# ==============================================================================
# Part 2: UTILITY FUNCTIONS
# ==============================================================================

def safe_print(message):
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

def extract_cn(distinguished_name):
    """
    Extracts the Common Name (CN) from a Distinguished Name (DN) string.
    e.g., "CN=Brenda Starks,OU=C0103..." -> "Brenda Starks"
    """
    if not distinguished_name or not isinstance(distinguished_name, str):
        return None

    match = re.search(r"CN=([^,]+)", distinguished_name)
    if match:
        return match.group(1)

    if "CN=" not in distinguished_name and "OU=" not in distinguished_name:
        return distinguished_name

    return distinguished_name

def get_api_headers():
    """Returns the standard authorization headers for Strapi."""
    return {
        "Authorization": f"Bearer {STRAPI_API_TOKEN}",
        "Content-Type": "application/json",
    }

def _send_email_message(subject, body):
    """Internal helper to send an email message using the global config."""
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = SMTP_USER
    msg["To"] = EMAIL_RECIPIENT
    msg.set_content(body)
    try:
        with smtplib.SMTP(SMTP_SERVER, SMTP_PORT, timeout=30) as server:
            server.starttls()
            server.login(SMTP_USER, SMTP_PASSWORD)
            server.send_message(msg)
        return True
    except Exception as e:
        safe_print(f"❌ An unexpected error occurred while sending the failure email. Error: {e}")
        return False

def send_script_error_email(sync_name, error_message, traceback_str, filename):
    """Sends an email notification for a critical script error."""
    safe_print(f"\nSending error email notification for file: {filename}...")
    subject = f"CRITICAL ERROR: {sync_name} Sync Script Failed for file: {filename}"
    body = f"""The {sync_name} data synchronization script encountered a critical error while processing '{filename}'.
The script has been halted, and the file has not been deleted.

Please review the error details below:
------------------------------------------------------------
Error Message: {error_message}
------------------------------------------------------------
Full Traceback:
{traceback_str}
------------------------------------------------------------

This is an automated message from the {sync_name} Sync Script. Config details used:
SMTP Server: {SMTP_SERVER}:{SMTP_PORT}
Recipient: {EMAIL_RECIPIENT}
Build: {SYNC_LOGIC_BUILD}
"""
    if _send_email_message(subject, body):
        safe_print("✅ Error email notification sent successfully.")

def send_staff_not_found_email(sync_name, unfound_staff_list, filename, is_emp_id=False):
    """
    Sends an email notification about staff members not found in Strapi.

    Supports:
      - list of dicts: [{"name": "...", "email": "..."}]
      - list of strings (EMPIDs) when is_emp_id=True
    """
    if not unfound_staff_list:
        return

    safe_print(f"\nSending email notification for {len(unfound_staff_list)} unfound staff member(s) from {sync_name}...")
    subject = f"ALERT: Staff Not Found in {sync_name} Sync from file: {filename}"

    body_lines = [
        f"The following entries were present in the {sync_name} report '{filename}' but could not be found in Strapi.",
        "As a result, their records were not linked to a staff profile.",
        "\nPlease review and add them to Strapi if necessary:",
        "-" * 40,
    ]

    if is_emp_id:
        for empid in unfound_staff_list:
            body_lines.append(f"  - EMPID: {empid}")
    else:
        for staff in unfound_staff_list:
            name = staff.get("name") if isinstance(staff, dict) else str(staff)
            email = staff.get("email") if isinstance(staff, dict) else ""
            body_lines.append(f"  - Name: {name}, Email: {email}")

    body_lines.append("-" * 40)
    body_lines.append(f"\nThis is an automated message from the {sync_name} Sync Script. Build: {SYNC_LOGIC_BUILD}")

    if _send_email_message(subject, "\n".join(body_lines)):
        safe_print("✅ Email notification sent successfully.")

def find_latest_file(folder_path, extension):
    """Finds the most recent file with the given extension in the folder."""
    try:
        files = [
            os.path.join(folder_path, f)
            for f in os.listdir(folder_path)
            if f.lower().endswith(extension)
        ]
        if not files:
            return None
        return max(files, key=os.path.getmtime)
    except FileNotFoundError:
        safe_print(f"Error: The import folder does not exist: '{folder_path}'")
        return None

def format_date_string(date_str, format_type):
    """
    Converts a date string to 'YYYY-MM-DD' format based on type.
    - 'webex': 'MM/DD/YY'
    - 'calabrio': 'Mon DD, YYYY' or 'Mon DD, YYYY...'
    """
    if not date_str or not isinstance(date_str, str):
        return None

    date_str = date_str.strip()
    try:
        if format_type == "webex":
            dt_object = datetime.datetime.strptime(date_str, "%m/%d/%y")
        elif format_type == "calabrio":
            date_part = date_str.split(" ")[0:3]
            dt_object = datetime.datetime.strptime(" ".join(date_part), "%b %d, %Y")
        else:
            return None

        return dt_object.strftime("%Y-%m-%d")
    except (ValueError, IndexError):
        safe_print(f"Warning: Could not parse date '{date_str}' with format type '{format_type}'.")
        return None

# ==============================================================================
# Part 3: SYNCHRONIZATION LOGIC (People_CC)
# ==============================================================================

def process_people_cc_csv(csv_path):
    """
    Reads 'people_cc_landing.csv' and syncs the data to the
    'Staff' collection in Strapi, using 'EmployeeID' as the unique key.

    NOTE: This keeps your existing documentId update logic (Strapi v5).
    """
    SYNC_NAME = "People_CC (Staff)"

    # Warm-up
    try:
        safe_print("Sending warm-up request to Render service...")
        requests.get(STRAPI_BASE_URL, timeout=30, verify=VERIFY_SSL)
        safe_print("Service is awake.")
    except requests.exceptions.RequestException as e:
        safe_print(f"Warm-up request failed: {e}. Proceeding anyway...")

    csv_filename = os.path.basename(csv_path)

    if not csv_path or not os.path.exists(csv_path):
        safe_print(f"❌ No valid {SYNC_NAME} file path provided or file does not exist: '{csv_path}'")
        return False

    safe_print(f"▶️  Starting {SYNC_NAME} sync process... | build={SYNC_LOGIC_BUILD} | file={__file__}")
    safe_print(f"▶️  Processing file: {csv_filename}")

    STAFF_COLUMN_MAPPING = {
        "employee_id": "EmployeeID",
        "email": "EmailAddress",
        "agentname": "DisplayName",
        "teamname": "Manager",
        "department": "Department",
        "jobtitle": "Title",
    }

    headers = get_api_headers()
    records_created = 0
    records_updated = 0
    records_skipped = 0
    should_delete_file = False
    items = []

    try:
        retries = 5
        delay = 5
        for i in range(retries):
            try:
                with open(csv_path, mode="r", encoding="utf-8-sig") as infile:
                    safe_print(f"  -> Attempt {i+1}: Successfully opened file.")
                    reader = csv.DictReader(infile)
                    items = list(reader)
                break
            except Exception as e:
                safe_print(f"  -> Attempt {i+1}/{retries} failed to open/read CSV: {e}")
                if i < retries - 1:
                    safe_print(f"     File might be locked. Retrying in {delay} seconds...")
                    time.sleep(delay)
                else:
                    safe_print("❌ CRITICAL: All attempts to open CSV failed.")
                    raise

        if not items:
            safe_print("CSV file is empty. Cleaning up.")
            should_delete_file = True
            return True

        safe_print(f"Found {len(items)} rows in the CSV to process.")

        for index, item in enumerate(items, 1):
            safe_print(f"--- Processing row {index} of {len(items)} ---")

            employee_id = item.get("EmployeeID")
            if not employee_id or not str(employee_id).strip():
                safe_print(f"⚠️  Skipping row {index}: 'EmployeeID' is missing or empty. Cannot sync record.")
                records_skipped += 1
                continue

            employee_id = str(employee_id).strip()
            safe_print(f"Syncing record for EmployeeID: {employee_id}")

            payload_data = {}
            for strapi_field, csv_col in STAFF_COLUMN_MAPPING.items():
                if csv_col in item:
                    value = item.get(csv_col)
                    payload_data[strapi_field] = value if value else None

            email_val = payload_data.get("email")
            if not email_val:
                safe_print(f"⚠️  Skipping row {index} (EmployeeID: {employee_id}): 'EmailAddress' is missing.")
                records_skipped += 1
                continue

            # --- DATA CLEANING ---
            team_name_raw = payload_data.get("teamname")
            if team_name_raw:
                team_name_clean = extract_cn(team_name_raw)
                team_name_clean = re.sub(r"\s+\d+$", "", team_name_clean).strip()
                if team_name_clean != team_name_raw:
                    safe_print(f"  -> Cleaned team name from '{team_name_raw}' to '{team_name_clean}'")
                payload_data["teamname"] = team_name_clean

            job_title_raw = payload_data.get("jobtitle")
            if job_title_raw:
                job_title_clean = job_title_raw.strip()
                if job_title_clean.lower() == "help desk tier 1":
                    payload_data["jobtitle"] = "Help Desk Technician I"
                    safe_print(f"  -> Cleaned job title from '{job_title_clean}' to 'Help Desk Technician I'")
                elif job_title_clean.lower() == "help desk tier 2":
                    payload_data["jobtitle"] = "Help Desk Technician II"
                    safe_print(f"  -> Cleaned job title from '{job_title_clean}' to 'Help Desk Technician II'")

            job_title_to_check = payload_data.get("jobtitle", "") or ""
            is_agent = False
            is_supervisor = False
            is_manager = False
            is_sr_manager = False

            if job_title_to_check:
                job_title_lower = job_title_to_check.lower()
                AGENT_TITLES = {
                    "contact center representative", "contact center representative ii", "contact center team lead",
                    "hd research", "help desk team lead", "help desk technician i", "help desk technician ii",
                    "it specialist i", "it specialist ii", "it specialist iii", "it specialist i temp",
                    "resolutions coordinator", "resolutions coordinator ii", "resolutions team lead",
                }

                if "sr manager" in job_title_lower:
                    is_sr_manager = True
                    safe_print(f"  -> Set isSrManager=True based on job title: {job_title_to_check}")
                elif "manager" in job_title_lower:
                    is_manager = True
                    safe_print(f"  -> Set isManager=True based on job title: {job_title_to_check}")
                elif "supervisor" in job_title_lower:
                    is_supervisor = True
                    safe_print(f"  -> Set isSupervisor=True based on job title: {job_title_to_check}")
                elif job_title_lower in AGENT_TITLES:
                    is_agent = True
                    safe_print(f"  -> Set isAgent=True based on job title: {job_title_to_check}")
                else:
                    safe_print(f"  -> No role flags set for job title: {job_title_to_check}. All roles set to False.")
            else:
                safe_print("  -> No job title found. All roles set to False.")

            payload_data["isAgent"] = is_agent
            payload_data["isSupervisor"] = is_supervisor
            payload_data["isManager"] = is_manager
            payload_data["isSrManager"] = is_sr_manager

            # isDr rule
            if employee_id.isdigit():
                payload_data["isDr"] = False
                safe_print("  -> Set isDr=False (EmployeeID is numeric)")
            else:
                payload_data["isDr"] = True
                safe_print("  -> Set isDr=True (EmployeeID is not purely numeric)")

            # isActive rule
            final_teamname = payload_data.get("teamname")
            final_jobtitle = job_title_to_check
            if not final_teamname:
                payload_data["isActive"] = False
                safe_print("  -> Set isActive=False (Teamname is null or empty)")
            elif "delete" in (final_jobtitle or "").lower():
                payload_data["isActive"] = False
                safe_print(f"  -> Set isActive=False (Jobtitle contains 'delete': {final_jobtitle})")
            else:
                payload_data["isActive"] = True
                safe_print("  -> Set isActive=True")

            api_payload = {"data": payload_data}

            try:
                # Step 1: Find by EmployeeID
                find_by_id_url = f"{API_BASE}/staffs?filters[employee_id][$eq]={employee_id}"
                id_response = requests.get(find_by_id_url, headers=headers, verify=VERIFY_SSL, timeout=30)
                id_response.raise_for_status()
                existing_entries_by_id = id_response.json().get("data", [])

                if existing_entries_by_id:
                    staff_doc_id = existing_entries_by_id[0].get("documentId")
                    if not staff_doc_id:
                        safe_print("  - ❌ ERROR: Found record but it's missing a 'documentId'. Skipping.")
                        records_skipped += 1
                        continue

                    safe_print(f"  - Found by EmployeeID. Updating documentId {staff_doc_id}...")
                    update_url = f"{API_BASE}/staffs/{staff_doc_id}"
                    update_response = requests.put(
                        update_url,
                        headers=headers,
                        data=json.dumps(api_payload),
                        verify=VERIFY_SSL,
                        timeout=30,
                    )
                    update_response.raise_for_status()
                    records_updated += 1
                    safe_print("  ✅ Successfully updated.")
                else:
                    # Step 2: Find by Email
                    safe_print(f"  - Not found by EmployeeID. Trying email: {email_val}")
                    find_by_email_url = f"{API_BASE}/staffs?filters[email][$eqi]={email_val}"
                    email_response = requests.get(find_by_email_url, headers=headers, verify=VERIFY_SSL, timeout=30)
                    email_response.raise_for_status()
                    existing_entries_by_email = email_response.json().get("data", [])

                    if existing_entries_by_email:
                        staff_doc_id = existing_entries_by_email[0].get("documentId")
                        if not staff_doc_id:
                            safe_print("  - ❌ ERROR: Found record but it's missing a 'documentId'. Skipping.")
                            records_skipped += 1
                            continue

                        staff_db_id = existing_entries_by_email[0].get("id")
                        safe_print(f"  - Found by Email. Updating documentId {staff_doc_id} (db id {staff_db_id})...")
                        update_url = f"{API_BASE}/staffs/{staff_doc_id}"
                        update_response = requests.put(
                            update_url,
                            headers=headers,
                            data=json.dumps(api_payload),
                            verify=VERIFY_SSL,
                            timeout=30,
                        )
                        update_response.raise_for_status()
                        records_updated += 1
                        safe_print("  ✅ Successfully updated (patched EmployeeID).")
                    else:
                        safe_print("  - Not found by Email. Creating new record...")
                        create_url = f"{API_BASE}/staffs"
                        create_response = requests.post(
                            create_url,
                            headers=headers,
                            data=json.dumps(api_payload),
                            verify=VERIFY_SSL,
                            timeout=30,
                        )
                        create_response.raise_for_status()
                        records_created += 1
                        safe_print("  ✅ Successfully created.")

            except requests.exceptions.HTTPError as e:
                safe_print(f"❌ FAILED API call for EmployeeID {employee_id}.")
                safe_print(f"  Status Code: {e.response.status_code}")
                safe_print(f"  Response: {e.response.text}")
                records_skipped += 1
            except requests.exceptions.RequestException as e:
                safe_print(f"❌ FAILED to connect to the API for EmployeeID {employee_id}.")
                safe_print(f"  Error: {e}")
                records_skipped += 1
                safe_print("\nStopping script due to a critical connection error.")
                should_delete_file = False
                break

        safe_print("\n======================================================")
        safe_print(f"✅ {SYNC_NAME} sync complete.")
        safe_print(f"  - Records Created: {records_created}")
        safe_print(f"  - Records Updated: {records_updated}")
        safe_print(f"  - Records Skipped: {records_skipped}")
        safe_print("======================================================")

        # Your original behavior
        safe_print("NOTE: Forcing file deletion even with skipped records.")
        should_delete_file = True

    except Exception as e:
        safe_print(f"\n❌ FAILED: An unexpected script error occurred: {e}")
        send_script_error_email(SYNC_NAME, str(e), traceback.format_exc(), csv_filename)
        should_delete_file = False
    finally:
        if should_delete_file and os.path.exists(csv_path):
            try:
                os.remove(csv_path)
                safe_print(f"\n🗑️  Processed and removed local file: {csv_filename}")
            except OSError as e:
                safe_print(f"⚠️  Could not remove file {csv_path}: {e}")
        else:
            safe_print(f"⚠️  File retained due to critical errors: {csv_filename}")

    safe_print(f"{SYNC_NAME} sync process finished.")
    return should_delete_file

# ==============================================================================
# Staff History Sync
# ==============================================================================

def process_staff_history_csv(csv_path):
    """
    Reads 'historicalcsv (1).csv' and creates new entries in the
    'Staff History' collection, linking them to existing staff members.
    """
    SYNC_NAME = "Staff History"
    csv_filename = os.path.basename(csv_path)

    if not os.path.exists(csv_path):
        safe_print(f"❌ {SYNC_NAME} Error: File not found at '{csv_path}'")
        return False

    safe_print(f"\n[{datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] ▶️  Starting {SYNC_NAME} sync... | build={SYNC_LOGIC_BUILD}")
    safe_print(f"▶️  Processing file: {csv_filename}")

    headers = get_api_headers()
    records_created = 0
    records_skipped = 0
    should_delete_file = False
    unfound_staff_ids = set()
    items = []

    try:
        retries = 5
        delay = 5

        for i in range(retries):
            try:
                with open(csv_path, mode="r", encoding="utf-8-sig") as infile:
                    safe_print(f"  -> Attempt {i+1}: Successfully opened file.")
                    reader = csv.DictReader(infile)
                    items = list(reader)
                break
            except Exception as e:
                safe_print(f"  -> Attempt {i+1}/{retries} failed to open/read CSV: {e}")
                if i < retries - 1:
                    safe_print(f"     File might be locked. Retrying in {delay} seconds...")
                    time.sleep(delay)
                else:
                    safe_print("❌ CRITICAL: All attempts to open CSV failed.")
                    raise

        if not items:
            safe_print("CSV file is empty. No records to process.")
            should_delete_file = True
            return True

        safe_print(f"Found {len(items)} rows in the CSV to process.")

        for index, item in enumerate(items, 1):
            emp_id = item.get("EMPID")
            if not emp_id or not str(emp_id).strip():
                safe_print(f"⚠️  Skipping row {index}: 'EMPID' is missing. Cannot link history.")
                records_skipped += 1
                continue

            emp_id = str(emp_id).strip()

            try:
                find_url = f"{API_BASE}/staffs?filters[employee_id][$eq]={emp_id}&fields[0]=id"
                response = requests.get(find_url, headers=headers, verify=VERIFY_SSL, timeout=30)
                response.raise_for_status()

                existing_staff = response.json().get("data", [])
                if not existing_staff:
                    safe_print(f"⚠️  Skipping history for EMPID {emp_id}: Staff member not found in Strapi.")
                    unfound_staff_ids.add(emp_id)
                    records_skipped += 1
                    continue

                staff_strapi_id = existing_staff[0]["id"]

                payload_data = {
                    "field_changed": item.get("Field"),
                    "old_value": item.get("OldValue"),
                    "new_value": item.get("NewValue"),
                    "change_date": item.get("ChangeDetect"),
                    "staff": staff_strapi_id,
                }
                api_payload = {"data": payload_data}

                create_url = f"{API_BASE}/staff-histories"
                create_response = requests.post(
                    create_url,
                    headers=headers,
                    data=json.dumps(api_payload),
                    verify=VERIFY_SSL,
                    timeout=30,
                )
                create_response.raise_for_status()
                records_created += 1
                safe_print(f"  ✅ Successfully created history record for EMPID {emp_id}.")

            except requests.exceptions.HTTPError as e:
                safe_print(f"❌ FAILED API call for history record (EMPID {emp_id}).")
                safe_print(f"  Status Code: {e.response.status_code}")
                safe_print(f"  Response: {e.response.text}")
                records_skipped += 1
            except requests.exceptions.RequestException as e:
                safe_print(f"❌ FAILED to connect to the API for EMPID {emp_id}.")
                safe_print(f"  Error: {e}")
                safe_print("\nStopping script due to a critical connection error.")
                should_delete_file = False
                break

        safe_print("\n======================================================")
        safe_print(f"✅ {SYNC_NAME} sync complete.")
        safe_print(f"  - Records Created: {records_created}")
        safe_print(f"  - Records Skipped: {records_skipped}")
        if unfound_staff_ids:
            safe_print(f"  - Could not find staff for {len(unfound_staff_ids)} unique EMPIDs.")
        safe_print("======================================================")

        if records_skipped == 0:
            should_delete_file = True

    except Exception as e:
        safe_print(f"\n❌ FAILED: An unexpected script error occurred: {e}")
        send_script_error_email(SYNC_NAME, str(e), traceback.format_exc(), csv_filename)
        should_delete_file = False
    finally:
        if unfound_staff_ids:
            send_staff_not_found_email(SYNC_NAME, list(unfound_staff_ids), csv_filename, is_emp_id=True)

        if should_delete_file and os.path.exists(csv_path):
            try:
                os.remove(csv_path)
                safe_print(f"\n🗑️  Processed and removed local file: {csv_filename}")
            except OSError as e:
                safe_print(f"⚠️  Could not remove file {csv_path}: {e}")
        else:
            safe_print(f"⚠️  File retained due to errors or skipped records: {csv_filename}")

    safe_print(f"[{datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {SYNC_NAME} sync process finished.")
    return should_delete_file

# ==============================================================================
# Part 4: SYNCHRONIZATION LOGIC (Quality)
# ==============================================================================

def process_quality_pdf(pdf_path):
    """
    Reads a Quality PDF, finds staff, and creates a distinct Strapi record
    for each score entry in the PDF.
    """
    SYNC_NAME = "Quality"

    if not pdf_path or not os.path.exists(pdf_path):
        safe_print(f"\n[{datetime.datetime.now()}] No new {SYNC_NAME} PDF file found to process.")
        return False

    pdf_filename = os.path.basename(pdf_path)
    safe_print(f"\n[{datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] ▶️  Starting {SYNC_NAME} sync process... | build={SYNC_LOGIC_BUILD}")
    safe_print(f"Processing {SYNC_NAME} report file: {pdf_filename}")

    should_delete_file = False
    unfound_staff = []

    try:
        pdf_records = []
        table_data = None
        retries = 5
        delay = 5
        for i in range(retries):
            try:
                with pdfplumber.open(pdf_path) as pdf_handle:
                    safe_print(f"  -> Attempt {i+1}: Successfully opened file.")
                    page = pdf_handle.pages[0]
                    table_settings = {
                        "vertical_strategy": "lines",
                        "horizontal_strategy": "lines",
                        "snap_tolerance": 5,
                        "intersection_tolerance": 5,
                    }
                    table_data = page.extract_table(table_settings)
                break
            except Exception as e:
                safe_print(f"  -> Attempt {i+1}/{retries} failed to open/read PDF: {e}")
                if i < retries - 1:
                    safe_print(f"     File might be locked. Retrying in {delay} seconds...")
                    time.sleep(delay)
                else:
                    safe_print("❌ CRITICAL: All attempts to open PDF failed.")
                    raise

        if not table_data or len(table_data) < 2:
            safe_print("No table data found in PDF. Cleaning up.")
            should_delete_file = True
            return True

        headers = ["Full Name", "Evaluated Date", "Email", "Total Score", "Evaluation ID"]

        last_agent_name = ""
        last_email = ""
        last_contact_time = ""

        for row in table_data[1:]:
            if not any(cell is not None and cell.strip() for cell in row):
                continue

            cleaned_row_values = [(cell or "").strip().replace("\n", " ") for cell in row]
            if len(cleaned_row_values) < 5:
                continue

            current_name = cleaned_row_values[0]
            current_contact_time = cleaned_row_values[1]
            current_email = cleaned_row_values[2]
            current_score = cleaned_row_values[3]
            current_eval_id = cleaned_row_values[4]

            if current_name:
                last_agent_name = current_name
            else:
                cleaned_row_values[0] = last_agent_name

            if current_contact_time:
                last_contact_time = current_contact_time
            else:
                cleaned_row_values[1] = last_contact_time

            if current_email:
                last_email = current_email
            else:
                cleaned_row_values[2] = last_email

            if not current_score and cleaned_row_values[2]:
                match = re.search(r"(.*?)(100|[0-9]{2})$", cleaned_row_values[2])
                if match:
                    cleaned_row_values[2] = match.group(1).strip()
                    current_score = match.group(2)
                    cleaned_row_values[3] = current_score
                    safe_print(f"  -> Recovered merged score '{current_score}' from email column.")

            final_score = cleaned_row_values[3]
            if final_score:
                record = dict(zip(headers, cleaned_row_values[:5]))
                pdf_records.append(record)

        if not pdf_records:
            safe_print("No valid records found after processing PDF table. Cleaning up.")
            should_delete_file = True
            return True

        safe_print(f"Found {len(pdf_records)} score records in the PDF. Syncing with Strapi API...")

        headers_api = {
            "Authorization": f"Bearer {STRAPI_API_TOKEN}",
            "Content-Type": "application/json",
        }
        records_created = 0
        records_skipped = 0
        api_errors = 0

        for item in pdf_records:
            agent_name = item.get("Full Name", "").strip()
            date_val = format_date_string(item.get("Evaluated Date"), "calabrio")
            person_email = item.get("Email", "").replace(" ", "").strip().lower()
            score_str = item.get("Total Score", "").strip().replace("%", "")
            eval_id = item.get("Evaluation ID", "").strip().replace(",", "")

            if not all([agent_name, date_val, person_email, score_str]):
                safe_print(f"Warning: Skipping record due to missing Name, Date, Email, or Score: {item}")
                records_skipped += 1
                continue

            safe_print(f"\n--- Processing: {agent_name} | Date: {date_val} | Score: {score_str} | ID: {eval_id} ---")

            staff_id = None
            try:
                staff_find_url = f"{API_BASE}/staffs?filters[email][$eqi]={person_email}"
                staff_response = requests.get(staff_find_url, headers=headers_api, verify=VERIFY_SSL)
                staff_response.raise_for_status()
                staff_data = staff_response.json().get("data", [])

                if staff_data:
                    staff_id = staff_data[0]["id"]
                    safe_print(f"  -> Found Staff ID: {staff_id}")
                else:
                    safe_print("  -> ⚠️  Warning: Staff member not found in Strapi. Record will be created without link.")
                    unfound_staff.append({"name": agent_name, "email": person_email})
            except requests.exceptions.RequestException as e:
                safe_print(f"  -> ❌ Error looking up staff member: {e}. Record will be created without link.")

            try:
                total_score_value = int(float(score_str))
            except (ValueError, TypeError):
                safe_print(f"  -> ⚠️ Warning: Could not convert score '{score_str}' to number. Skipping record.")
                records_skipped += 1
                continue

            api_data = {
                "date": date_val,
                "agentname": agent_name,
                "email": person_email,
                "totalscore": total_score_value,
                "evalID": eval_id,
                "staff": staff_id,
            }

            api_payload = {"data": api_data}

            try:
                safe_print("  -> Creating new entry...")
                create_url = f"{API_BASE}/qualities"
                response = requests.post(create_url, headers=headers_api, data=json.dumps(api_payload), verify=VERIFY_SSL)
                response.raise_for_status()
                records_created += 1
            except requests.exceptions.HTTPError as http_err:
                safe_print("  -> ❌ FAILED to create entry via API.")
                safe_print(f"      Status Code: {http_err.response.status_code}")
                safe_print(f"      Response: {http_err.response.text}")
                api_errors += 1
            except requests.exceptions.RequestException as req_err:
                safe_print(f"  -> ❌ FAILED API connection: {req_err}")
                api_errors += 1

        if api_errors > 0:
            safe_print(f"\n❌ {SYNC_NAME} sync finished with {api_errors} API errors.")
            should_delete_file = False
        elif records_skipped > 0:
            safe_print(f"\n⚠️ {SYNC_NAME} sync finished. Created: {records_created}, Skipped: {records_skipped}.")
            should_delete_file = False
        else:
            safe_print(f"\n✅ {SYNC_NAME} sync complete. Created: {records_created}.")
            should_delete_file = True

    except Exception as e:
        safe_print(f"\n❌ FAILED: An unexpected script error occurred outside the main loop: {e}")
        send_script_error_email(SYNC_NAME, str(e), traceback.format_exc(), pdf_filename)
        should_delete_file = False
    finally:
        if unfound_staff:
            send_staff_not_found_email(SYNC_NAME, unfound_staff, pdf_filename)

        if should_delete_file and os.path.exists(pdf_path):
            try:
                os.remove(pdf_path)
                safe_print(f"\nProcessed successfully and removed local file: {pdf_filename}")
            except OSError as remove_error:
                safe_print(f"\n⚠️ Processed successfully but FAILED to remove local file: {pdf_filename}. Error: {remove_error}")
                send_script_error_email(SYNC_NAME, f"File deletion failed: {remove_error}", traceback.format_exc(), pdf_filename)
        elif not should_delete_file and os.path.exists(pdf_path):
            safe_print(f"⚠️  File retained due to errors or skipped records during processing: {pdf_filename}")

    safe_print(f"[{datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {SYNC_NAME} sync process finished.")
    return should_delete_file

# ==============================================================================
# Part 5: SYNCHRONIZATION LOGIC (Webex)
# ==============================================================================

def process_webex_csv(csv_path):
    """
    Reads a Webex CSV report, and upserts the data into the 'webexes' collection in Strapi.
    """
    SYNC_NAME = "Webex"

    if not csv_path or not os.path.exists(csv_path):
        safe_print(f"\n[{datetime.datetime.now()}] No new {SYNC_NAME} CSV file found to process.")
        return False

    csv_filename = os.path.basename(csv_path)
    safe_print(f"\n[{datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] ▶️  Starting {SYNC_NAME} sync process... | build={SYNC_LOGIC_BUILD}")
    safe_print(f"Processing {SYNC_NAME} report file: {csv_filename}")

    should_delete_file = False
    unfound_staff = []
    items = []

    try:
        retries = 5
        delay = 5

        for i in range(retries):
            try:
                with open(csv_path, mode="r", encoding="utf-8-sig") as infile:
                    safe_print(f"  -> Attempt {i+1}: Successfully opened file.")
                    next(infile)
                    next(infile)
                    reader = csv.DictReader(infile)
                    items = list(reader)
                break
            except Exception as e:
                safe_print(f"  -> Attempt {i+1}/{retries} failed to open/read CSV: {e}")
                if i < retries - 1:
                    safe_print(f"     File might be locked. Retrying in {delay} seconds...")
                    time.sleep(delay)
                else:
                    safe_print("❌ CRITICAL: All attempts to open CSV failed.")
                    raise

        if not items:
            safe_print("CSV file is empty or contains no data rows. Cleaning up.")
            should_delete_file = True
            return True

        safe_print(f"Found {len(items)} rows in the CSV. Syncing with Strapi API...")

        headers = {
            "Authorization": f"Bearer {STRAPI_API_TOKEN}",
            "Content-Type": "application/json",
        }
        upserted_count = 0
        skipped_count = 0

        for item in items:
            date_val = format_date_string(item.get("Interval"), "webex")
            agent_name = item.get("Agent Name", "").strip()
            agent_login = item.get("Agent Login", "").strip().lower()

            if not agent_name or not date_val or not agent_login:
                safe_print(f"Warning: Skipping record due to missing Name, Date, or Email: {item}")
                skipped_count += 1
                continue

            safe_print(f"\n--- Processing {SYNC_NAME} for: {agent_name} on {date_val} ---")

            staff_id = None
            try:
                safe_print(f"  -> Looking for Staff member with email: {agent_login}")
                staff_find_url = f"{API_BASE}/staffs?filters[email][$eqi]={agent_login}"
                staff_response = requests.get(staff_find_url, headers=headers, verify=VERIFY_SSL)
                staff_response.raise_for_status()
                staff_data = staff_response.json().get("data", [])

                if staff_data:
                    staff_id = staff_data[0]["id"]
                    safe_print(f"       ✅ Found Staff ID: {staff_id}")
                else:
                    safe_print(f"       ⚠️  Warning: Staff member not found. {SYNC_NAME} record will not be linked.")
                    unfound_staff.append({"name": agent_name, "email": agent_login})
            except requests.exceptions.RequestException as e:
                safe_print(f"       ❌ Error looking up staff member: {e}")

            try:
                inbound_count_raw = item.get("Inbound Connected Count")
                outbound_count_raw = item.get("Outbound Connected Count")
                total_inbound_time_raw = item.get("Total Inbound Handled Time")
                total_outbound_time_raw = item.get("Total Outbound Handled Time")

                inbound_count = int(inbound_count_raw) if inbound_count_raw and int(inbound_count_raw) != 0 else None
                outbound_count = int(outbound_count_raw) if outbound_count_raw and int(outbound_count_raw) != 0 else None
                inbound_time = total_inbound_time_raw if total_inbound_time_raw and total_inbound_time_raw != "00:00:00" else None
                outbound_time = total_outbound_time_raw if total_outbound_time_raw and total_outbound_time_raw != "00:00:00" else None

                api_data = {
                    "date": date_val,
                    "agentname": agent_name,
                    "email": agent_login,
                    "inbound_connected_count": inbound_count,
                    "outbound_connected_count": outbound_count,
                    "total_inbound_handled_time": inbound_time,
                    "total_outbound_handled_time": outbound_time,
                    "staff": staff_id,
                }
                api_payload = {"data": {k: v for k, v in api_data.items()}}

            except (ValueError, TypeError) as e:
                safe_print(f"  -> ⚠️  Skipping record for {agent_name} due to data conversion error: {e}")
                skipped_count += 1
                continue

            # Upsert by (agentname + date)
            find_params = {
                "filters[agentname][$eqi]": agent_name,
                "filters[date][$eq]": date_val,
                "pagination[pageSize]": 10,
            }
            find_response = requests.get(f"{API_BASE}/webexes", headers=headers, params=find_params, verify=VERIFY_SSL)
            find_response.raise_for_status()
            existing_data = find_response.json().get("data", [])

            if existing_data:
                first = existing_data[0]
                update_key = first.get("documentId") or first.get("id")
                safe_print(f"  -> Found existing record. Updating using key={update_key!r} (documentId={first.get('documentId')!r}, id={first.get('id')!r})")
                update_url = f"{API_BASE}/webexes/{update_key}"
                response = requests.put(update_url, headers=headers, data=json.dumps(api_payload), verify=VERIFY_SSL)
            else:
                safe_print("  -> No record found. Creating new entry...")
                create_url = f"{API_BASE}/webexes"
                response = requests.post(create_url, headers=headers, data=json.dumps(api_payload), verify=VERIFY_SSL)

            response.raise_for_status()
            upserted_count += 1

        safe_print(f"\n✅ {SYNC_NAME} sync complete. Processed: {upserted_count}, Skipped: {skipped_count}.")
        should_delete_file = True

    except requests.exceptions.HTTPError as e:
        safe_print("\n❌ FAILED: An API error occurred.")
        safe_print(f"    Status Code: {e.response.status_code}")
        safe_print(f"    Response: {e.response.text}")
        send_script_error_email(SYNC_NAME, str(e), traceback.format_exc(), csv_filename)
        should_delete_file = False
    except Exception as e:
        safe_print(f"\n❌ FAILED: An unexpected script error occurred: {e}")
        send_script_error_email(SYNC_NAME, str(e), traceback.format_exc(), csv_filename)
        should_delete_file = False
    finally:
        if unfound_staff:
            send_staff_not_found_email(SYNC_NAME, unfound_staff, csv_filename)

        if should_delete_file and os.path.exists(csv_path):
            os.remove(csv_path)
            safe_print(f"Processed and removed local file: {csv_filename}")
        elif not should_delete_file:
            safe_print(f"⚠️  File retained due to errors: {csv_filename}")

    safe_print(f"[{datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {SYNC_NAME} sync process finished.")
    return should_delete_file

# ==============================================================================
# Part 6: SYNCHRONIZATION LOGIC (WFM)  - Strapi v5 (documentId updates)
# ==============================================================================

def process_wfm_pdf(pdf_path):
    """
    Strapi v5 WFM sync:
      - UPDATE uses documentId when present (falls back to id)
      - Adherence stored as BIGINT scaled 16 decimals:
          0.9271205139853332 -> "9271205139853332"
      - Upsert key: (date + email)
      - Updates ALL duplicates found for that key
      - Uses requests json= payload
      - Heavy logging so you can verify which code is running
    """
    from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

    SYNC_NAME = "WFM"

    # ---- unmistakable stamps ----
    safe_print(f"✅ ENTER process_wfm_pdf | build={SYNC_LOGIC_BUILD} | fn_id={id(process_wfm_pdf)} | file={__file__}")
    safe_print(f"🔎 STRAPI_BASE_URL={STRAPI_BASE_URL!r} | API_BASE={API_BASE!r} | VERIFY_SSL={VERIFY_SSL!r}")
    safe_print("✅ NEW WFM PATH ACTIVE: BIGINT + v5 documentId update (if you see this, you're on the updated code)")

    def clean_cell(x):
        return (x or "").replace("\n", " ").strip()

    def row_is_empty(row):
        return not any(clean_cell(c) for c in (row or []))

    def idx_of(header_lc, *needles):
        for n in needles:
            n = n.lower()
            for i, h in enumerate(header_lc):
                if n in h:
                    return i
        return None

    def parse_adherence_bigint(raw, scale_decimals=16):
        """
        Convert adherence into scaled BIGINT string.

        Inputs supported:
          "0.9271205139853332" -> "9271205139853332"
          "92.71205139853332%" -> "9271205139853332"
          "92.71"              -> treated as percent -> "9271000000000000"
          None / "-" / ""      -> None
        """
        if raw is None:
            return None

        s = str(raw).strip()
        if not s or s in ("-", "—") or s.upper() == "N/A":
            return None

        s = s.replace(",", "").replace("\u200b", "").strip()
        is_percent = False
        if s.endswith("%"):
            is_percent = True
            s = s[:-1].strip()

        m = re.search(r"(\d+(?:\.\d+)?)", s)
        if not m:
            return None

        try:
            val = Decimal(m.group(1))
        except (InvalidOperation, ValueError):
            return None

        # If it looks like a percent (explicit % OR > 1), convert to fraction.
        if is_percent or val > 1:
            val = val / Decimal("100")

        # Clamp to 0..1
        if val < 0:
            val = Decimal("0")
        if val > 1:
            val = Decimal("1")

        q = Decimal("1." + ("0" * scale_decimals))
        val_q = val.quantize(q, rounding=ROUND_HALF_UP)

        scaled = (val_q * (Decimal(10) ** scale_decimals)).to_integral_value(rounding=ROUND_HALF_UP)
        return str(scaled)  # return string to avoid any JSON bigint issues

    if not pdf_path or not os.path.exists(pdf_path):
        safe_print(f"\n[{datetime.datetime.now()}] No new {SYNC_NAME} PDF file found to process.")
        return False

    pdf_filename = os.path.basename(pdf_path)
    safe_print(f"\n[{datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] ▶️  Starting {SYNC_NAME} sync process... | build={SYNC_LOGIC_BUILD}")
    safe_print(f"Processing {SYNC_NAME} report file: {pdf_filename}")

    should_delete_file = False
    unfound_staff = []

    try:
        table_settings = {
            "vertical_strategy": "lines",
            "horizontal_strategy": "lines",
            "snap_tolerance": 5,
            "intersection_tolerance": 5,
        }

        retries = 5
        delay = 5
        table_data = None

        for i in range(retries):
            try:
                with pdfplumber.open(pdf_path) as pdf:
                    safe_print(f"  -> Attempt {i+1}: Successfully opened file.")
                    page = pdf.pages[0]
                    table_data = page.extract_table(table_settings) or page.extract_table()
                break
            except Exception as e:
                safe_print(f"  -> Attempt {i+1}/{retries} failed to open/read PDF: {e}")
                if i < retries - 1:
                    safe_print(f"     File might be locked. Retrying in {delay} seconds...")
                    time.sleep(delay)
                else:
                    safe_print("❌ CRITICAL: All attempts to open PDF failed.")
                    raise

        if not table_data or len(table_data) < 2:
            safe_print("No table data found in the PDF. Cleaning up.")
            should_delete_file = True
            return True

        header_row = [clean_cell(c) for c in table_data[0]]
        header_lc = [h.lower() for h in header_row]

        idx_team = idx_of(header_lc, "team name", "team")
        idx_name = idx_of(header_lc, "person name", "name")
        idx_date = idx_of(header_lc, "shift start date", "start date", "date")
        idx_email = idx_of(header_lc, "person email", "email")
        idx_adh = idx_of(header_lc, "adherence")

        if None in (idx_team, idx_name, idx_date, idx_email):
            idx_team, idx_name, idx_date, idx_email = 0, 1, 2, 3
        if idx_adh is None:
            idx_adh = 4

        items = []
        for raw_row in table_data[1:]:
            if row_is_empty(raw_row):
                continue

            row = [clean_cell(c) for c in raw_row]
            max_idx = max(idx_team, idx_name, idx_date, idx_email, idx_adh)
            if len(row) <= max_idx:
                row += [""] * (max_idx + 1 - len(row))

            items.append({
                "teamname": row[idx_team],
                "agentname": row[idx_name],
                "date_raw": row[idx_date],
                "email": (row[idx_email] or "").strip().lower(),
                "adherence_raw": row[idx_adh] if idx_adh < len(row) else "",
            })

        if not items:
            safe_print("PDF table was empty after processing. Cleaning up.")
            should_delete_file = True
            return True

        safe_print(f"Found {len(items)} rows in the PDF. Syncing with Strapi API...")

        headers = {
            "Authorization": f"Bearer {STRAPI_API_TOKEN}",
            "Content-Type": "application/json",
        }

        upserted_count = 0
        skipped_count = 0
        missing_adherence = 0

        for item in items:
            agent_name = (item.get("agentname") or "").strip()
            date_iso = format_date_string(item.get("date_raw"), "calabrio")
            person_email = (item.get("email") or "").strip().lower()

            if not all([agent_name, date_iso, person_email]):
                skipped_count += 1
                continue

            safe_print(f"\n--- Processing {SYNC_NAME} for: {agent_name} on {date_iso} ---")

            # staff lookup (relations use DB id)
            staff_id = None
            staff_find_url = f"{API_BASE}/staffs?filters[email][$eqi]={person_email}"
            safe_print(f"🔎 STAFF LOOKUP GET url={staff_find_url}")
            staff_resp = requests.get(staff_find_url, headers=headers, verify=VERIFY_SSL, timeout=30)
            staff_resp.raise_for_status()
            staff_data = staff_resp.json().get("data", [])
            if staff_data:
                staff_id = staff_data[0]["id"]
                safe_print(f"  -> Found Staff ID: {staff_id}")
            else:
                safe_print(f"  -> ⚠️ Staff not found for {person_email}")
                unfound_staff.append({"name": agent_name, "email": person_email})

            # adherence conversion
            adh_raw = item.get("adherence_raw")
            adh_bigint = parse_adherence_bigint(adh_raw, scale_decimals=16)
            safe_print(f"🧮 ADHERENCE CONVERT | raw={adh_raw!r} -> bigint={adh_bigint!r} (scale=16)")
            if adh_bigint is None:
                missing_adherence += 1

            payload = {
                "data": {
                    "date": date_iso,
                    "teamname": item.get("teamname") or None,
                    "agentname": agent_name,
                    "email": person_email,
                    "staff": staff_id,
                    "adherence": adh_bigint,  # BIGINT as STRING
                }
            }

            # Upsert key = (date + email)
            find_params = {
                "filters[date][$eq]": date_iso,
                "filters[email][$eqi]": person_email,
                "pagination[pageSize]": 25,
            }
            find_url = f"{API_BASE}/wfms"
            safe_print(f"🔎 FIND GET url={find_url} params={find_params}")
            find_resp = requests.get(
                find_url,
                headers=headers,
                params=find_params,
                verify=VERIFY_SSL,
                timeout=30,
            )
            find_resp.raise_for_status()
            existing = find_resp.json().get("data", [])

            if existing:
                safe_print(f"🔎 EXISTING[0] keys={list(existing[0].keys())}")
                safe_print(f"🔎 EXISTING[0] id={existing[0].get('id')!r} documentId={existing[0].get('documentId')!r}")

                safe_print(f"  -> ⚠️ WARNING: Found {len(existing)} duplicates. Updating ALL of them.")
                for i, rec in enumerate(existing, 1):
                    record_id = rec.get("id")
                    record_doc_id = rec.get("documentId")
                    update_key = record_doc_id or record_id

                    safe_print(
                        f"  -> Updating duplicate {i}/{len(existing)} using "
                        f"{'documentId' if record_doc_id else 'id'}={update_key!r} "
                        f"(documentId={record_doc_id!r}, id={record_id!r})"
                    )

                    update_url = f"{API_BASE}/wfms/{update_key}"
                    safe_print(f"🚀 PUT update_url={update_url}")
                    safe_print(f"🚀 PUT payload(head)={json.dumps(payload)[:600]}...")

                    resp = requests.put(update_url, headers=headers, json=payload, verify=VERIFY_SSL, timeout=30)

                    if resp.status_code >= 400:
                        safe_print(f"  -> ❌ API error {resp.status_code}: {resp.text}")
                        resp.raise_for_status()
            else:
                create_url = f"{API_BASE}/wfms"
                safe_print("  -> No record found. Creating new entry...")
                safe_print(f"🚀 POST create_url={create_url}")
                safe_print(f"🚀 POST payload(head)={json.dumps(payload)[:600]}...")
                resp = requests.post(create_url, headers=headers, json=payload, verify=VERIFY_SSL, timeout=30)

                if resp.status_code >= 400:
                    safe_print(f"  -> ❌ API error {resp.status_code}: {resp.text}")
                    resp.raise_for_status()

            safe_print("  -> ✅ Upsert success.")
            upserted_count += 1

        safe_print(
            f"\n✅ {SYNC_NAME} sync complete. Processed: {upserted_count}, "
            f"Skipped: {skipped_count}, Missing adherence: {missing_adherence}."
        )
        should_delete_file = True

    except requests.exceptions.HTTPError as e:
        safe_print("\n❌ FAILED: An API error occurred.")
        safe_print(f"    Status Code: {e.response.status_code}")
        safe_print(f"    Response: {e.response.text}")
        send_script_error_email(SYNC_NAME, str(e), traceback.format_exc(), pdf_filename)
        should_delete_file = False

    except Exception as e:
        safe_print(f"\n❌ FAILED: An unexpected script error occurred: {e}")
        send_script_error_email(SYNC_NAME, str(e), traceback.format_exc(), pdf_filename)
        should_delete_file = False

    finally:
        if unfound_staff:
            send_staff_not_found_email(SYNC_NAME, unfound_staff, pdf_filename)

        if should_delete_file and os.path.exists(pdf_path):
            os.remove(pdf_path)
            safe_print(f"\nProcessed and removed local file: {pdf_filename}")
        elif not should_delete_file:
            safe_print(f"⚠️  File retained due to errors: {pdf_filename}")

    safe_print(f"[{datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {SYNC_NAME} sync process finished.")
    return should_delete_file

# ==============================================================================
# Part 7: MAIN EXECUTION
# ==============================================================================

def run_all_syncs():
    """Executes the main logic for all data synchronization processes based on FOLDERS_TO_WATCH config."""

    sync_map = {
        "people_cc_sync": {"function": process_people_cc_csv, "ext": ".csv", "file_name": "people_cc_landing (1).csv"},
        "staff_history_sync": {"function": process_staff_history_csv, "ext": ".csv", "file_name": "historicalcsv (1).csv"},
        "quality_sync": {"function": process_quality_pdf, "ext": ".pdf", "file_name": None},
        "webex_sync": {"function": process_webex_csv, "ext": ".csv", "file_name": None},
        "wfm_sync": {"function": process_wfm_pdf, "ext": ".pdf", "file_name": None},
    }

    PRIORITY_SYNC_ORDER = ["people_cc_sync", "staff_history_sync"]
    processed_sync_names = set()

    safe_print(f"\n[{datetime.datetime.now()}] --- Processing Priority Syncs --- | build={SYNC_LOGIC_BUILD}")
    for sync_name in PRIORITY_SYNC_ORDER:
        processed_sync_names.add(sync_name)

        folder_path = None
        for path, name in FOLDERS_TO_WATCH.items():
            if name == sync_name:
                folder_path = path
                break

        if not folder_path:
            safe_print(f"Warning: Priority sync '{sync_name}' not found in FOLDERS_TO_WATCH config.")
            continue

        sync_info = sync_map.get(sync_name)
        if not sync_info:
            safe_print(f"Warning: Unknown sync name '{sync_name}' in priority list.")
            continue

        file_to_process = os.path.join(folder_path, sync_info["file_name"])
        if os.path.exists(file_to_process):
            sync_function = sync_info["function"]
            sync_function(file_to_process)
        else:
            safe_print(f"\n[{datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] No file found for '{sync_name}' at: {file_to_process}")

    safe_print(f"\n[{datetime.datetime.now()}] --- Processing Standard Syncs --- | build={SYNC_LOGIC_BUILD}")
    for folder_path, sync_name in FOLDERS_TO_WATCH.items():
        if sync_name in processed_sync_names:
            continue

        processed_sync_names.add(sync_name)

        sync_info = sync_map.get(sync_name)
        if not sync_info:
            safe_print(f"Warning: Unknown sync name '{sync_name}' found in FOLDERS_TO_WATCH.")
            continue

        sync_function = sync_info["function"]
        extension = sync_info["ext"]

        latest_file = find_latest_file(folder_path, extension)
        if latest_file:
            sync_function(latest_file)
        else:
            safe_print(f"\n[{datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] No new {sync_name.replace('_sync', '').capitalize()} file found in: {folder_path}")

if __name__ == "__main__":
    safe_print(f"\n[{datetime.datetime.now()}] --- STARTING ALL SYNCHRONIZATION PROCESSES (Config-Driven) --- | build={SYNC_LOGIC_BUILD}")
    run_all_syncs()
    safe_print(f"\n[{datetime.datetime.now()}] --- ALL SYNCHRONIZATION PROCESSES FINISHED --- | build={SYNC_LOGIC_BUILD}")

# ==============================================================================
# Part 8: Public API for GUI and Watcher Scripts
# ==============================================================================

SYNC_FUNCTION_MAP = {
    "people_cc_sync": process_people_cc_csv,
    "staff_history_sync": process_staff_history_csv,
    "quality_sync": process_quality_pdf,
    "webex_sync": process_webex_csv,
    "wfm_sync": process_wfm_pdf,
}

def run_sync_by_name(sync_name, file_path):
    """
    Public function to run a specific synchronization logic.
    Used by the GUI/Watcher based on the file type detected.
    """
    safe_print(
        f"✅ run_sync_by_name CALLED | build={SYNC_LOGIC_BUILD} | sync={sync_name} | "
        f"file={file_path} | module={__file__}"
    )

    if sync_name in SYNC_FUNCTION_MAP:
        safe_print(f"Invoking specific sync: {sync_name} for file: {os.path.basename(file_path)}")
        return SYNC_FUNCTION_MAP[sync_name](file_path)
    else:
        safe_print(f"ERROR: Unknown synchronization function name: {sync_name}")
        return False
