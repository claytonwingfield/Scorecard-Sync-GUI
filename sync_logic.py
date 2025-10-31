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
import time  # <--- Added for retry logic
from email.message import EmailMessage
import pdfplumber

# --- Import the ConfigManager class ---
try:
    from config_manager import ConfigManager
except ImportError:
    print("FATAL ERROR: Could not import ConfigManager. Please ensure config_manager.py is in the script directory.")
    sys.exit(1)

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
# Change the current working directory to that script's directory
os.chdir(SCRIPT_DIR)
# -------------------------

# Now, ConfigManager() will look for 'config.json' in the correct directory
# Its __init__ method automatically calls _load_config()
CONFIG = ConfigManager()

# --- REMOVED REDUNDANT LINE ---
# The line CONFIG._load_config() was here, but it is not needed
# as the ConfigManager() constructor already loads the config.
# ------------------------------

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
# Note: This mapping is hardcoded as it defines the data structure relationship,
# not the environment configuration.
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
        # If sys.stdout is None, do nothing (e.g., in a detached thread).
    except Exception:
        pass # Ignore all errors related to printing

def _send_email_message(subject, body):
    """Internal helper to send an email message using the global config."""
    msg = EmailMessage()
    msg['Subject'] = subject
    msg['From'] = SMTP_USER # Use SMTP_USER as sender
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
        # --- MODIFICATION START: Add retry logic for opening the CSV file ---
        retries = 5
        delay = 5  # 5-second delay
        
        for i in range(retries):
            try:
                with open(csv_path, mode='r', encoding='utf-8-sig') as infile:
                    safe_print(f"  -> Attempt {i+1}: Successfully opened file.")
                    reader = csv.DictReader(infile)
                    items = list(reader)
                break # Success
            except Exception as e:
                safe_print(f"  -> Attempt {i+1}/{retries} failed to open/read CSV: {e}")
                if i < retries - 1:
                    safe_print(f"     File might be locked. Retrying in {delay} seconds...")
                    time.sleep(delay)
                else:
                    safe_print("❌ CRITICAL: All attempts to open CSV failed.")
                    raise
        # --- MODIFICATION END ---

        if not items:
            safe_print("CSV file is empty. Cleaning up.")
            should_delete_file = True
            return True # Empty, but processed successfully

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
            
            # Data Cleaning/Transformation
            department_raw = payload_data.get("department", "")
            payload_data["department"] = "Help Desk" if department_raw == "Help Desk Call Center" else department_raw
            
            job_title_raw = payload_data.get("jobtitle", "")
            payload_data["jobtitle"] = "Help Desk Technician I" if job_title_raw == "Help Desk Tier 1" else job_title_raw
            
            api_payload = {"data": payload_data}

            # Perform API calls
            try:
                # FIND: Check if staff member exists by email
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
                break # Exit loop on connection error

        # Final Summary
        safe_print("\n======================================================")
        safe_print(f"✅ {SYNC_NAME} sync complete.")
        safe_print(f"  - Records Created: {records_created}")
        safe_print(f"  - Records Updated: {records_updated}")
        safe_print(f"  - Records Skipped: {records_skipped}")
        safe_print("======================================================")
        
        if records_skipped == 0:
            should_delete_file = True

    except Exception as e:
        # This block will catch the file-open error if all retries fail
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
        pdf_records = [] # Store processed dicts directly

        # --- Retry logic for opening the file (Keep this) ---
        table_data = None
        retries = 5
        delay = 5
        for i in range(retries):
            try:
                with pdfplumber.open(pdf_path) as pdf_handle:
                    safe_print(f"  -> Attempt {i+1}: Successfully opened file.")
                    page = pdf_handle.pages[0]
                    # Use default table settings, they often handle newlines okay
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

        # --- SIMPLIFIED PDF ROW PROCESSING ---
        headers = ["Full Name", "Contact Start Time", "Email", "Total Score"]
        last_agent_name = ""
        last_email = ""
        last_contact_time = ""

        for row in table_data[1:]: # Start from the second row (skip header)
            if not any(cell is not None and cell.strip() for cell in row): # Skip fully empty/None rows
                 continue

            # Clean each cell and handle potential None values
            cleaned_row_values = [(cell or "").strip().replace('\n', ' ') for cell in row]

            # Fill in blank values based on the previous row
            current_name = cleaned_row_values[0]
            current_contact_time = cleaned_row_values[1]
            current_email = cleaned_row_values[2]
            current_score = cleaned_row_values[3] # Score is always in the 4th column

            # Fill name
            if current_name:
                last_agent_name = current_name
            else:
                cleaned_row_values[0] = last_agent_name

            # Fill contact time
            if current_contact_time:
                last_contact_time = current_contact_time
            else:
                 cleaned_row_values[1] = last_contact_time

            # Fill email
            if current_email:
                last_email = current_email
            else:
                 cleaned_row_values[2] = last_email

            # Create record dict only if there's a score
            if current_score: # Check if the score cell itself had content
                record = dict(zip(headers, cleaned_row_values))
                pdf_records.append(record)
            elif not current_name and not current_contact_time and not current_email:
                 # If only score was missing on a blank line, ignore it.
                 safe_print(f"  -> Skipping row with missing score after filling blanks: {cleaned_row_values}")
            # Potentially add more sophisticated row skipping logic if needed

        # --- END SIMPLIFIED PROCESSING ---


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
        api_errors = 0 # Counter for API call failures


        # Loop through the processed records (items)
        for item in pdf_records:
            agent_name = item.get("Full Name", "").strip()
            # Use 'calabrio' format specifier for date parsing
            date_val = format_date_string(item.get("Contact Start Time"), 'calabrio')
            person_email = item.get("Email", "").replace(" ", "").strip().lower()
            score_str = item.get("Total Score", "").strip().replace('%', '') # Get score string


            # Check essential fields again after processing
            if not all([agent_name, date_val, person_email, score_str]): # Ensure score_str is present
                safe_print(f"Warning: Skipping record due to missing Name, Date, Email, or Score after processing: {item}")
                records_skipped += 1
                continue

            safe_print(f"\n--- Processing Record: {agent_name} ({person_email}) on {date_val} with Score: {score_str} ---")

            # Step 1: Find Staff (Keep this, link if possible)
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
                 # Continue processing, just won't link


            # Step 2: Prepare Payload (Convert score)
            total_score_value = None
            try:
                # Attempt conversion, allow float in case of decimals, then convert to int
                total_score_value = int(float(score_str))
            except (ValueError, TypeError):
                safe_print(f"  -> ⚠️ Warning: Could not convert score '{score_str}' to number. Skipping record.")
                records_skipped += 1
                continue # Skip if score isn't a valid number


            api_data = {
                "date": date_val,
                "agentname": agent_name,
                "email": person_email,
                "totalscore": total_score_value,
                "staff": staff_id # Will be None if staff wasn't found or lookup failed
            }
            # Remove staff key ONLY if staff_id is None AND you don't want to send 'null'
            # If your Strapi field allows null, it's better to send it explicitly
            api_payload = {"data": api_data}
            # Example if you MUST remove null staff:
            # api_payload = {"data": {k: v for k, v in api_data.items() if k != 'staff' or v is not None}}


            # --- ALWAYS CREATE ---
            # Step 3: Create a new Quality Record
            try:
                safe_print(f"  -> Creating new entry...")
                create_url = f"{STRAPI_BASE_URL}/qualities"
                response = requests.post(create_url, headers=headers_api, data=json.dumps(api_payload), verify=VERIFY_SSL)
                response.raise_for_status() # Check if POST was successful
                records_created += 1
            except requests.exceptions.HTTPError as http_err:
                # Specific handling for API errors during creation
                safe_print(f"  -> ❌ FAILED to create entry via API.")
                safe_print(f"     Status Code: {http_err.response.status_code}")
                try: response_text = http_err.response.text
                except: response_text = "(Could not retrieve response text)"
                safe_print(f"     Response: {response_text}")
                api_errors += 1 # Increment API error count
                # Decide whether to continue processing other records or stop
                # continue # Uncomment to skip to next record on API failure
            except requests.exceptions.RequestException as req_err:
                # Handle connection errors etc.
                 safe_print(f"  -> ❌ FAILED API connection: {req_err}")
                 api_errors += 1
                 # Maybe stop processing altogether if connection fails?
                 # raise req_err # Uncomment to stop the whole sync

        # --- END Loop through pdf_records ---


        # --- Final Outcome Decision ---
        if api_errors > 0:
            safe_print(f"\n❌ {SYNC_NAME} sync finished with {api_errors} API errors.")
            should_delete_file = False # Don't delete if any API call failed
        elif records_skipped > 0:
            safe_print(f"\n⚠️ {SYNC_NAME} sync finished. Created: {records_created}, Skipped: {records_skipped}.")
            should_delete_file = False # Keep file if records were skipped due to data issues
        else:
            safe_print(f"\n✅ {SYNC_NAME} sync complete. Created: {records_created}.")
            should_delete_file = True # OK to delete if no errors and no skips


    except Exception as e:
        # Catch errors during PDF processing or unexpected issues
        safe_print(f"\n❌ FAILED: An unexpected script error occurred outside the main loop: {e}")
        send_script_error_email(SYNC_NAME, str(e), traceback.format_exc(), pdf_filename)
        should_delete_file = False
    finally:
        # Staff not found email (only informational, doesn't prevent deletion by itself)
        if unfound_staff:
            send_staff_not_found_email(SYNC_NAME, unfound_staff, pdf_filename)

        # File deletion logic based on should_delete_file flag
        if should_delete_file and os.path.exists(pdf_path):
            try:
                os.remove(pdf_path)
                safe_print(f"\nProcessed successfully and removed local file: {pdf_filename}")
            except OSError as remove_error:
                 safe_print(f"\n⚠️ Processed successfully but FAILED to remove local file: {pdf_filename}. Error: {remove_error}")
                 send_script_error_email(SYNC_NAME, f"File deletion failed: {remove_error}", traceback.format_exc(), pdf_filename) # Notify about deletion failure

        elif not should_delete_file and os.path.exists(pdf_path):
             safe_print(f"⚠️  File retained due to errors or skipped records during processing: {pdf_filename}")
        elif not os.path.exists(pdf_path):
             safe_print(f"File {pdf_filename} seems to have been removed externally.")


    safe_print(f"[{datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {SYNC_NAME} sync process finished.")
    return should_delete_file # Return final status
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
        # --- MODIFICATION START: Add retry logic for opening the CSV file ---
        retries = 5
        delay = 5  # 5-second delay
        
        for i in range(retries):
            try:
                with open(csv_path, mode='r', encoding='utf-8-sig') as infile:
                    safe_print(f"  -> Attempt {i+1}: Successfully opened file.")
                    # Skip the first two header rows
                    next(infile)
                    next(infile)
                    reader = csv.DictReader(infile)
                    items = list(reader)
                break # Success
            except Exception as e:
                safe_print(f"  -> Attempt {i+1}/{retries} failed to open/read CSV: {e}")
                if i < retries - 1:
                    safe_print(f"     File might be locked. Retrying in {delay} seconds...")
                    time.sleep(delay)
                else:
                    safe_print("❌ CRITICAL: All attempts to open CSV failed.")
                    raise
        # --- MODIFICATION END ---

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
            
            # Step 1: Find the corresponding Staff member by email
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

            # Step 2: Prepare the data payload (with 0 -> null conversion)
            try:
                # Get raw values from CSV
                inbound_count_raw = item.get("Inbound Connected Count")
                outbound_count_raw = item.get("Outbound Connected Count")
                total_inbound_time_raw = item.get("Total Inbound Handled Time")
                total_outbound_time_raw = item.get("Total Outbound Handled Time")
                
                # Convert "0" or "00:00:00" to None, otherwise cast to the correct type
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

            # Step 3: Upsert the Webex record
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
        # This block will catch the file-open error if all retries fail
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
        
        # --- MODIFICATION START: Add retry logic for opening the file ---
        table_data = None
        retries = 5
        delay = 5  # 5-second delay

        for i in range(retries):
            try:
                # Try to open the file using the 'with' statement
                with pdfplumber.open(pdf_path) as pdf_handle:
                    safe_print(f"  -> Attempt {i+1}: Successfully opened file.")
                    # Extract data *inside* the 'with' block
                    page = pdf_handle.pages[0]
                    table_data = page.extract_table()
                
                # If we get here, the 'with' block succeeded
                break  # Exit the retry loop

            except Exception as e:
                # This exception block will catch the 'NoneType' error
                safe_print(f"  -> Attempt {i+1}/{retries} failed to open/read PDF: {e}")
                if i < retries - 1:
                    safe_print(f"     File might be locked. Retrying in {delay} seconds...")
                    time.sleep(delay)
                else:
                    # This was the last attempt, re-raise the exception
                    safe_print("❌ CRITICAL: All attempts to open PDF failed.")
                    raise  # Re-raise the last exception
        
        # --- MODIFICATION END ---
        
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
        # --- MODIFICATION: Renamed variable ---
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

            # Step 2: Prepare Payload
            adherence_value = None
            adherence_str = item.get("Adherence (%)", "").strip()
            if adherence_str:
                try:
                    percentage = float(adherence_str)
                    if percentage <= 1.0:
                         percentage = percentage * 100
                    
                    adherence_value = round(percentage)
                    if adherence_value == 0:
                        adherence_value = None
                except (ValueError, TypeError):
                    adherence_value = None

            api_data = {
                "date": date_val,
                "teamname": item.get("Team Name"),
                "adherence": adherence_value,
                "agentname": agent_name,
                "email": person_email,
                "staff": staff_id
            }
            api_payload = {"data": {k: v for k, v in api_data.items() if v is not None}}

            # =================== MODIFICATION START ===================
            # Step 3: Upsert WFM Record (Find, then Update or Create)
            safe_print(f"  -> Looking for existing record for {agent_name} on {date_val}...")
            find_params = {
                "filters[agentname][$eqi]": agent_name,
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
            # =================== MODIFICATION END =====================

        # --- MODIFICATION: Updated print message ---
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

    # Map the folder names used in config_manager.py FOLDERS_TO_WATCH back to their sync logic.
    sync_map = {
        "people_cc_sync": {"function": process_people_cc_csv, "ext": ".csv"},
        "quality_sync": {"function": process_quality_pdf, "ext": ".pdf"},
        "webex_sync": {"function": process_webex_csv, "ext": ".csv"},
        "wfm_sync": {"function": process_wfm_pdf, "ext": ".pdf"},
    }

    # People_CC has special logic (command-line argument handling)
    people_cc_folder = next((folder for folder, sync_name in FOLDERS_TO_WATCH.items() if sync_name == "people_cc_sync"), None)
    
    file_to_process = None
    # 1. Check for command-line argument first (highest priority for People_CC)
    if len(sys.argv) > 1:
        file_to_process = sys.argv[1]
    # 2. If no argument, look for the file in the configured People_CC folder
    elif people_cc_folder:
        file_to_process = find_latest_file(people_cc_folder, '.csv')

    if file_to_process:
        process_people_cc_csv(file_to_process)
    else:
        safe_print(f"\n[{datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] No new People_CC export file found to process.")


    # Process all other syncs by iterating through the FOLDERS_TO_WATCH
    for folder_path, sync_name in FOLDERS_TO_WATCH.items():
        if sync_name == "people_cc_sync":
            continue # Already handled above

        sync_info = sync_map.get(sync_name)
        if not sync_info:
            safe_print(f"Warning: Unknown sync name '{sync_name}' found in FOLDERS_TO_WATCH.")
            continue

        sync_function = sync_info["function"]
        extension = sync_info["ext"]

        latest_file = find_latest_file(folder_path, extension)
        if latest_file:
            # Call the respective sync function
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