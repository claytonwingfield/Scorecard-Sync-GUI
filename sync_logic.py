# ==============================================================================
# Master Data Synchronization Logic (sync_logic.py)
#
# This script consolidates synchronization logic for People_CC, Quality, Webex,
# and WFM data. All configurations (API keys, file paths, email settings) are
# loaded dynamically using ConfigManager from config_manager.py.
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
import re  # <--- ADDED
from email.message import EmailMessage
import pdfplumber

# --- Import the ConfigManager class ---
try:
    from config_manager import ConfigManager
except ImportError:
    print("FATAL ERROR: Could not import ConfigManager. Please ensure config_manager.py is in the script directory.")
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

# --- People_CC Mapping (Specific) ---
PEOPLE_CC_COLUMN_MAPPING = {
    "ManagerName": "teamname",
    "DisplayName": "agentname",
    "Email": "email",
    "Department": "department",
    "JobTitle": "jobtitle",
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

def _send_email_message(subject, body):
    """Internal helper to send an email message using the global config."""
    msg = EmailMessage()
    msg['Subject'] = subject
    msg['From'] = SMTP_USER
    msg['To'] = EMAIL_RECIPIENT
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
"""
    if _send_email_message(subject, body):
        safe_print("✅ Error email notification sent successfully.")

def send_staff_not_found_email(sync_name, unfound_staff_list, filename):
    """Sends an email notification about staff members not found in Strapi."""
    if not unfound_staff_list:
        return
    safe_print(f"\nSending email notification for {len(unfound_staff_list)} unfound staff member(s) from {sync_name}...")
    subject = f"ALERT: Staff Not Found in {sync_name} Sync from file: {filename}"

    body_lines = [
        f"The following staff members were present in the {sync_name} report '{filename}' but could not be found in Strapi.",
        "As a result, their records were not linked to a staff profile.",
        "\nPlease review and add them to Strapi if necessary:",
        "-" * 40
    ]
    for staff in unfound_staff_list:
        body_lines.append(f"  - Name: {staff['name']}, Email: {staff['email']}")
    body_lines.append("-" * 40)
    body_lines.append(f"\nThis is an automated message from the {sync_name} Sync Script.")

    if _send_email_message(subject, "\n".join(body_lines)):
        safe_print("✅ Email notification sent successfully.")

def find_latest_file(folder_path, extension):
    """Finds the most recent file with the given extension in the folder."""
    try:
        files = [os.path.join(folder_path, f) for f in os.listdir(folder_path) if f.lower().endswith(extension)]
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
        if format_type == 'webex':
            dt_object = datetime.datetime.strptime(date_str, '%m/%d/%y')
        elif format_type == 'calabrio':
            date_part = date_str.split(' ')[0:3]
            dt_object = datetime.datetime.strptime(" ".join(date_part), '%b %d, %Y')
        else:
            return None

        return dt_object.strftime('%Y-%m-%d')
    except (ValueError, IndexError):
        safe_print(f"Warning: Could not parse date '{date_str}' with format type '{format_type}'.")
        return None

# -----------------------------
# NEW: Decimal-safe adherence parsing (NO rounding)
# -----------------------------

def parse_percent_str_to_float(s):
    """
    Accepts: '94.2123%', '94.2123', ' 94.2123 % ', numeric values.
    Returns float 94.2123 or None.
    """
    if s is None:
        return None
    if isinstance(s, (int, float)):
        val = float(s)
        return val if (val == val and abs(val) != float("inf")) else None

    s = str(s).strip()
    if not s:
        return None

    s = s.replace("%", "").strip()
    # strip weird PDF artifacts but keep digits, minus, dot
    s = re.sub(r"[^0-9\.\-]", "", s)

    if s in ("", "-", ".", "-."):
        return None

    try:
        return float(s)
    except ValueError:
        return None

def float_to_str_preserve(val):
    """
    Float -> string without forcing 2 decimals.
    """
    if val is None:
        return None
    return repr(float(val))

def build_adherence_text_map_from_pdf_text(pdf_text):
    """
    Best-effort: build {email: '94.2123'} from raw PDF text.
    Looks for lines containing an email and a percent value.
    Keeps full precision.
    """
    if not pdf_text:
        return {}

    text_map = {}

    # Process line-by-line for stability
    for line in pdf_text.splitlines():
        if "@loves.com" not in line.lower():
            continue

        # Find email(s)
        emails = re.findall(r"[A-Za-z0-9._%+\-]+@loves\.com", line, flags=re.IGNORECASE)
        if not emails:
            continue

        # Find percent-like numbers, prefer ones with decimals (e.g. 94.2123%)
        # Capture numbers optionally followed by %
        nums = re.findall(r"(\d{1,3}(?:\.\d{1,10})?)\s*%?", line)
        if not nums:
            continue

        # Pick the last numeric token in the line (often the adherence at end)
        candidate = nums[-1]
        val = parse_percent_str_to_float(candidate)
        if val is None:
            continue

        for email in emails:
            text_map[email.strip().lower()] = float_to_str_preserve(val)

    return text_map


# ==============================================================================
# Part 3: SYNCHRONIZATION LOGIC (People_CC)
# ==============================================================================

def process_people_cc_csv(csv_path):
    """
    Reads a People_CC CSV file and syncs the data to Strapi by creating new entries
    or updating existing ones based on the 'email' field.
    """
    SYNC_NAME = "People_CC"
    csv_filename = os.path.basename(csv_path)

    if not csv_path or not os.path.exists(csv_path):
        safe_print(f"❌ No valid {SYNC_NAME} file path provided or file does not exist: '{csv_path}'")
        return False

    safe_print(f"\n[{datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] ▶️  Starting {SYNC_NAME} sync process...")
    safe_print(f"▶️  Processing {SYNC_NAME} file: {csv_filename}")

    headers = {
        "Authorization": f"Bearer {STRAPI_API_TOKEN}",
        "Content-Type": "application/json"
    }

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
                with open(csv_path, mode='r', encoding='utf-8-sig') as infile:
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
            safe_print(f"\n--- Processing row {index} of {len(items)} ---")

            csv_email_header = "Email"
            email_val = item.get(csv_email_header)
            if not email_val or not email_val.strip():
                safe_print(f"⚠️  Skipping row {index}: '{csv_email_header}' field is missing or empty.")
                records_skipped += 1
                continue

            safe_print(f"Syncing record for: {email_val}")

            payload_data = {}
            for csv_header, strapi_field in PEOPLE_CC_COLUMN_MAPPING.items():
                if csv_header in item:
                    payload_data[strapi_field] = item.get(csv_header)

            department_raw = payload_data.get("department", "")
            payload_data["department"] = "Help Desk" if department_raw == "Help Desk Call Center" else department_raw

            job_title_raw = payload_data.get("jobtitle", "")
            payload_data["jobtitle"] = "Help Desk Technician I" if job_title_raw == "Help Desk Tier 1" else job_title_raw

            api_payload = {"data": payload_data}

            try:
                find_url = f"{STRAPI_BASE_URL}/staffs?filters[email][$eq]={email_val}"
                response = requests.get(find_url, headers=headers, verify=VERIFY_SSL)
                response.raise_for_status()

                existing_entries = response.json().get("data", [])

                if existing_entries:
                    staff_id = existing_entries[0]['id']
                    safe_print(f"  - Entry exists with ID {staff_id}. Updating...")
                    update_url = f"{STRAPI_BASE_URL}/staffs/{staff_id}"

                    update_response = requests.put(
                        update_url,
                        headers=headers,
                        data=json.dumps(api_payload),
                        verify=VERIFY_SSL
                    )
                    update_response.raise_for_status()

                    records_updated += 1
                    safe_print(f"  ✅ Successfully updated.")
                else:
                    safe_print("  - Entry does not exist. Creating...")
                    create_url = f"{STRAPI_BASE_URL}/staffs"

                    create_response = requests.post(
                        create_url,
                        headers=headers,
                        data=json.dumps(api_payload),
                        verify=VERIFY_SSL
                    )
                    create_response.raise_for_status()

                    records_created += 1
                    safe_print(f"  ✅ Successfully created.")

            except requests.exceptions.HTTPError as e:
                safe_print(f"❌ FAILED API call for {email_val}.")
                safe_print(f"  Status Code: {e.response.status_code}")
                safe_print(f"  Response: {e.response.text}")
                records_skipped += 1
                should_delete_file = False
            except requests.exceptions.RequestException as e:
                safe_print(f"❌ FAILED to connect to the API for {email_val}.")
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

        if records_skipped == 0:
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
    safe_print(f"\n[{datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] ▶️  Starting {SYNC_NAME} sync process...")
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
                    table_data = page.extract_table()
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

        headers = ["Full Name", "Contact Start Time", "Email", "Total Score"]
        last_agent_name = ""
        last_email = ""
        last_contact_time = ""

        for row in table_data[1:]:
            if not any(cell is not None and cell.strip() for cell in row):
                continue

            cleaned_row_values = [(cell or "").strip().replace('\n', ' ') for cell in row]

            current_name = cleaned_row_values[0]
            current_contact_time = cleaned_row_values[1]
            current_email = cleaned_row_values[2]
            current_score = cleaned_row_values[3]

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

            if current_score:
                record = dict(zip(headers, cleaned_row_values))
                pdf_records.append(record)
            elif not current_name and not current_contact_time and not current_email:
                safe_print(f"  -> Skipping row with missing score after filling blanks: {cleaned_row_values}")

        if not pdf_records:
            safe_print("No valid records found after processing PDF table. Cleaning up.")
            should_delete_file = True
            return True

        safe_print(f"Found {len(pdf_records)} score records in the PDF. Syncing with Strapi API...")

        headers_api = {
            "Authorization": f"Bearer {STRAPI_API_TOKEN}",
            "Content-Type": "application/json"
        }
        records_created = 0
        records_skipped = 0
        api_errors = 0

        for item in pdf_records:
            agent_name = item.get("Full Name", "").strip()
            date_val = format_date_string(item.get("Contact Start Time"), 'calabrio')
            person_email = item.get("Email", "").replace(" ", "").strip().lower()
            score_str = item.get("Total Score", "").strip().replace('%', '')

            if not all([agent_name, date_val, person_email, score_str]):
                safe_print(f"Warning: Skipping record due to missing Name, Date, Email, or Score after processing: {item}")
                records_skipped += 1
                continue

            safe_print(f"\n--- Processing Record: {agent_name} ({person_email}) on {date_val} with Score: {score_str} ---")

            staff_id = None
            try:
                staff_find_url = f"{STRAPI_BASE_URL}/staffs?filters[email][$eqi]={person_email}"
                staff_response = requests.get(staff_find_url, headers=headers_api, verify=VERIFY_SSL)
                staff_response.raise_for_status()
                staff_data = staff_response.json().get("data", [])

                if staff_data:
                    staff_id = staff_data[0]['id']
                    safe_print(f"  -> Found Staff ID: {staff_id}")
                else:
                    safe_print(f"  -> ⚠️  Warning: Staff member not found in Strapi. Record will be created without link.")
                    unfound_staff.append({"name": agent_name, "email": person_email})
            except requests.exceptions.RequestException as e:
                safe_print(f"  -> ❌ Error looking up staff member: {e}. Record will be created without link.")

            total_score_value = None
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
                "staff": staff_id
            }
            api_payload = {"data": api_data}

            try:
                safe_print(f"  -> Creating new entry...")
                create_url = f"{STRAPI_BASE_URL}/qualities"
                response = requests.post(create_url, headers=headers_api, data=json.dumps(api_payload), verify=VERIFY_SSL)
                response.raise_for_status()
                records_created += 1
            except requests.exceptions.HTTPError as http_err:
                safe_print(f"  -> ❌ FAILED to create entry via API.")
                safe_print(f"     Status Code: {http_err.response.status_code}")
                try:
                    response_text = http_err.response.text
                except:
                    response_text = "(Could not retrieve response text)"
                safe_print(f"     Response: {response_text}")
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
        elif not os.path.exists(pdf_path):
            safe_print(f"File {pdf_filename} seems to have been removed externally.")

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
    safe_print(f"\n[{datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] ▶️  Starting {SYNC_NAME} sync process...")
    safe_print(f"Processing {SYNC_NAME} report file: {csv_filename}")

    should_delete_file = False
    unfound_staff = []
    items = []

    try:
        retries = 5
        delay = 5
        for i in range(retries):
            try:
                with open(csv_path, mode='r', encoding='utf-8-sig') as infile:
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
            "Content-Type": "application/json"
        }
        upserted_count = 0
        skipped_count = 0

        for item in items:
            date_val = format_date_string(item.get("Interval"), 'webex')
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
                staff_find_url = f"{STRAPI_BASE_URL}/staffs?filters[email][$eqi]={agent_login}"
                staff_response = requests.get(staff_find_url, headers=headers, verify=VERIFY_SSL)
                staff_response.raise_for_status()
                staff_data = staff_response.json().get("data", [])

                if staff_data:
                    staff_id = staff_data[0]['id']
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
                    "staff": staff_id
                }
                api_payload = {"data": {k: v for k, v in api_data.items()}}

            except (ValueError, TypeError) as e:
                safe_print(f"  -> ⚠️  Skipping record for {agent_name} due to data conversion error: {e}")
                skipped_count += 1
                continue

            find_params = {
                "filters[agentname][$eqi]": agent_name,
                "filters[date][$eq]": date_val
            }
            find_response = requests.get(f"{STRAPI_BASE_URL}/webexes", headers=headers, params=find_params, verify=VERIFY_SSL)
            find_response.raise_for_status()
            existing_data = find_response.json().get("data", [])

            if existing_data:
                record_id = existing_data[0]['id']
                safe_print(f"  -> Found existing record ID {record_id}. Updating...")
                update_url = f"{STRAPI_BASE_URL}/webexes/{record_id}"
                response = requests.put(update_url, headers=headers, data=json.dumps(api_payload), verify=VERIFY_SSL)
            else:
                safe_print(f"  -> No record found. Creating new entry...")
                create_url = f"{STRAPI_BASE_URL}/webexes"
                response = requests.post(create_url, headers=headers, data=json.dumps(api_payload), verify=VERIFY_SSL)

            response.raise_for_status()
            upserted_count += 1

        safe_print(f"\n✅ {SYNC_NAME} sync complete. Processed: {upserted_count}, Skipped: {skipped_count}.")
        should_delete_file = True

    except requests.exceptions.HTTPError as e:
        safe_print(f"\n❌ FAILED: An API error occurred.")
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
# Part 6: SYNCHRONIZATION LOGIC (WFM)
# ==============================================================================

def process_wfm_pdf(pdf_path):
    """
    Reads a WFM PDF, finds related staff, and creates data in the 'wfms' collection.

    UPDATED:
    - Build a text-based adherence map from PDF text by email (full precision)
    - Parse table adherence and prefer it if present
    - Fallback to text map if table is blank
    - NO rounding
    """
    SYNC_NAME = "WFM"

    if not pdf_path or not os.path.exists(pdf_path):
        safe_print(f"\n[{datetime.datetime.now()}] No new {SYNC_NAME} PDF file found to process.")
        return False

    pdf_filename = os.path.basename(pdf_path)
    safe_print(f"\n[{datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] ▶️  Starting {SYNC_NAME} sync process...")
    safe_print(f"Processing {SYNC_NAME} report file: {pdf_filename}")

    should_delete_file = False
    unfound_staff = []

    try:
        items = []

        table_data = None
        retries = 5
        delay = 5

        pdf_text_first_page = ""
        adherence_text_map = {}

        for i in range(retries):
            try:
                with pdfplumber.open(pdf_path) as pdf_handle:
                    safe_print(f"  -> Attempt {i+1}: Successfully opened file.")
                    page = pdf_handle.pages[0]

                    # 1) Extract table
                    table_data = page.extract_table()

                    # 2) Extract text for the adherence map (best-effort)
                    try:
                        pdf_text_first_page = page.extract_text() or ""
                    except Exception:
                        pdf_text_first_page = ""

                break

            except Exception as e:
                safe_print(f"  -> Attempt {i+1}/{retries} failed to open/read PDF: {e}")
                if i < retries - 1:
                    safe_print(f"     File might be locked. Retrying in {delay} seconds...")
                    time.sleep(delay)
                else:
                    safe_print("❌ CRITICAL: All attempts to open PDF failed.")
                    raise

        # Build adherence map AFTER we have text
        adherence_text_map = build_adherence_text_map_from_pdf_text(pdf_text_first_page)

        if adherence_text_map:
            safe_print(f"  -> Parsed adherence values from text for {len(adherence_text_map)} emails.")
        else:
            safe_print(f"  -> Parsed adherence values from text for 0 emails.")

        if not table_data or len(table_data) < 2:
            safe_print("No table data found in the PDF. Cleaning up.")
            should_delete_file = True
            return True

        pdf_headers = ["Team Name", "Person Name", "Shift Start Date", "Person Email", "Adherence (%)"]
        for row in table_data[1:]:
            cleaned_row = [cell.replace('\n', ' ') if cell else "" for cell in row]
            items.append(dict(zip(pdf_headers, cleaned_row)))

        if not items:
            safe_print("PDF table was empty after processing. Cleaning up.")
            should_delete_file = True
            return True

        safe_print(f"Found {len(items)} rows in the PDF. Syncing with Strapi API...")

        headers = {
            "Authorization": f"Bearer {STRAPI_API_TOKEN}",
            "Content-Type": "application/json"
        }

        upserted_count = 0
        skipped_count = 0

        for item in items:
            agent_name = item.get("Person Name", "").strip()
            date_val = format_date_string(item.get("Shift Start Date"), 'calabrio')
            person_email = item.get("Person Email", "").strip().lower()

            if not all([agent_name, date_val, person_email]):
                safe_print(f"Warning: Skipping record due to missing Name, Date, or Email: {item}")
                skipped_count += 1
                continue

            safe_print(f"\n--- Processing {SYNC_NAME} for: {agent_name} on {date_val} ---")

            # Step 1: Find Staff
            staff_id = None
            staff_find_url = f"{STRAPI_BASE_URL}/staffs?filters[email][$eqi]={person_email}"

            staff_response = requests.get(staff_find_url, headers=headers, verify=VERIFY_SSL)
            staff_response.raise_for_status()
            staff_data = staff_response.json().get("data", [])

            if staff_data:
                staff_id = staff_data[0]['id']
                safe_print(f"  -> Found Staff ID: {staff_id}")
            else:
                safe_print(f"  -> ⚠️  Warning: Staff member not found.")
                unfound_staff.append({"name": agent_name, "email": person_email})

            # Step 2: Prepare Payload (NO ROUNDING, prefer table, fallback to text_map)
            adherence_table_raw = (item.get("Adherence (%)") or "").strip()
            adherence_text_raw = adherence_text_map.get(person_email)  # already a string like '94.2123' or None

            table_val = parse_percent_str_to_float(adherence_table_raw)
            text_val = parse_percent_str_to_float(adherence_text_raw)

            chosen_val = table_val if table_val is not None else text_val

            safe_print(
                f"  -> adherence (table)='{adherence_table_raw}'  "
                f"(text_map)={repr(adherence_text_raw)}  => {repr(float_to_str_preserve(chosen_val))}"
            )

            api_data = {
                "date": date_val,
                "teamname": item.get("Team Name"),
                "adherence": chosen_val,   # send numeric to Strapi
                "agentname": agent_name,
                "email": person_email,
                "staff": staff_id
            }

            # Keep behavior: don't send nulls (including adherence=None) if you prefer
            api_payload = {"data": {k: v for k, v in api_data.items() if v is not None}}

            # Step 3: Upsert WFM Record (Find, then Update or Create)
            safe_print(f"  -> Looking for existing record for {person_email} on {date_val}...")
            find_params = {
                "filters[email][$eqi]": person_email,
                "filters[date][$eq]": date_val
            }
            find_response = requests.get(f"{STRAPI_BASE_URL}/wfms", headers=headers, params=find_params, verify=VERIFY_SSL)
            find_response.raise_for_status()
            existing_data = find_response.json().get("data", [])

            if existing_data:
                record_id = existing_data[0]['id']
                safe_print(f"  -> Found existing record ID {record_id}. Updating...")
                update_url = f"{STRAPI_BASE_URL}/wfms/{record_id}"
                response = requests.put(update_url, headers=headers, data=json.dumps(api_payload), verify=VERIFY_SSL)
            else:
                safe_print(f"  -> No record found. Creating new entry...")
                create_url = f"{STRAPI_BASE_URL}/wfms"
                response = requests.post(create_url, headers=headers, data=json.dumps(api_payload), verify=VERIFY_SSL)

            response.raise_for_status()
            upserted_count += 1

        safe_print(f"\n✅ {SYNC_NAME} sync complete. Processed: {upserted_count}, Skipped: {skipped_count}.")
        should_delete_file = True

    except requests.exceptions.HTTPError as e:
        safe_print(f"\n❌ FAILED: An API error occurred.")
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
    """Executes the main logic for all four data synchronization processes based on FOLDERS_TO_WATCH config."""

    sync_map = {
        "people_cc_sync": {"function": process_people_cc_csv, "ext": ".csv"},
        "quality_sync": {"function": process_quality_pdf, "ext": ".pdf"},
        "webex_sync": {"function": process_webex_csv, "ext": ".csv"},
        "wfm_sync": {"function": process_wfm_pdf, "ext": ".pdf"},
    }

    people_cc_folder = next((folder for folder, sync_name in FOLDERS_TO_WATCH.items() if sync_name == "people_cc_sync"), None)

    file_to_process = None
    if len(sys.argv) > 1:
        file_to_process = sys.argv[1]
    elif people_cc_folder:
        file_to_process = find_latest_file(people_cc_folder, '.csv')

    if file_to_process:
        process_people_cc_csv(file_to_process)
    else:
        safe_print(f"\n[{datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] No new People_CC export file found to process.")

    for folder_path, sync_name in FOLDERS_TO_WATCH.items():
        if sync_name == "people_cc_sync":
            continue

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
    safe_print(f"\n[{datetime.datetime.now()}] --- STARTING ALL SYNCHRONIZATION PROCESSES (Config-Driven) ---")
    run_all_syncs()
    safe_print(f"\n[{datetime.datetime.now()}] --- ALL SYNCHRONIZATION PROCESSES FINISHED ---")

# ==============================================================================
# Part 8: Public API for GUI and Watcher Scripts
# ==============================================================================

SYNC_FUNCTION_MAP = {
    "people_cc_sync": process_people_cc_csv,
    "quality_sync": process_quality_pdf,
    "webex_sync": process_webex_csv,
    "wfm_sync": process_wfm_pdf,
}

def run_sync_by_name(sync_name, file_path):
    """
    Public function to run a specific synchronization logic.
    Used by the GUI/Watcher based on the file type detected.
    """
    if sync_name in SYNC_FUNCTION_MAP:
        safe_print(f"Invoking specific sync: {sync_name} for file: {os.path.basename(file_path)}")
        return SYNC_FUNCTION_MAP[sync_name](file_path)
    else:
        safe_print(f"ERROR: Unknown synchronization function name: {sync_name}")
        return False
