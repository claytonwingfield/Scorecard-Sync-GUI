import os
import requests
import datetime
import pdfplumber
import sys
import json
import smtplib
import traceback
from email.message import EmailMessage

# ==============================================================================
# Part 1: CONFIGURATION
# ==============================================================================
# --- Strapi API Configuration ---
STRAPI_URL = "https://backend-scorecard.onrender.com/api"
STRAPI_API_TOKEN = "98e3bbe926434afe10e7c70aec2d30de5a58ba208e0192ac1490dd9c9d38f9f0af20b57c9a9f0143d01bb307d56ace9471383fbfdc16e3c8a7c3b724437fc3cb678fc0458667659c73b4ad7b7d8f4502a34132f9b5fdbfd5428ff47c886e620b4779d5c9fde7fb24fd6f6c084aefa9d836df75a84c87dcd99d6ec55218519e81"
IMPORT_FOLDER = r"C:\Users\svchd\OneDrive - Loves\Attachments\Calabrio\QA" # Folder for Quality PDFs

# --- NEW: SSL Verification Bypass ---
# Set to 'False' if you encounter SSLError (e.g., behind a corporate proxy/firewall
# performing SSL inspection). Set to 'True' for security if possible.
VERIFY_SSL = False

# --- Email Alert Configuration ---
SMTP_SERVER = "smtp-mail.outlook.com"
SMTP_PORT = 587
SMTP_USER = "svchda@outlook.com"
SMTP_PASSWORD = "Robana#!!" # Consider using environment variables
EMAIL_SENDER = "svchda@outlook.com"
EMAIL_RECIPIENT = "clayton.wingfield@loves.com"
# ==============================================================================


def send_script_error_email(error_message, traceback_str, pdf_filename):
    """Sends an email notification for a critical script error."""
    print(f"\nSending error email notification for file: {pdf_filename}...")
    msg = EmailMessage()
    msg['Subject'] = f"CRITICAL ERROR: Quality Sync Script Failed for file: {pdf_filename}"
    msg['From'] = EMAIL_SENDER
    msg['To'] = EMAIL_RECIPIENT
    body = f"""The Quality data synchronization script encountered a critical error while processing '{pdf_filename}'.
The script has been halted, and the file has not been deleted.

Please review the error details below:
------------------------------------------------------------
Error Message: {error_message}
------------------------------------------------------------
Full Traceback:
{traceback_str}
------------------------------------------------------------

This is an automated message from the Quality Sync Script."""
    msg.set_content(body)
    try:
        with smtplib.SMTP(SMTP_SERVER, SMTP_PORT, timeout=30) as server:
            server.starttls()
            server.login(SMTP_USER, SMTP_PASSWORD)
            server.send_message(msg)
        print("✅ Error email notification sent successfully.")
    except Exception as e:
        print(f"❌ An unexpected error occurred while sending the failure email. Error: {e}")


def send_staff_not_found_email(unfound_staff_list, pdf_filename):
    """Sends an email notification about staff members not found in Strapi."""
    if not unfound_staff_list:
        return
    print(f"\nSending email notification for {len(unfound_staff_list)} unfound staff member(s)...")
    msg = EmailMessage()
    msg['Subject'] = f"ALERT: Staff Not Found in Quality Sync from file: {pdf_filename}"
    msg['From'] = EMAIL_SENDER
    msg['To'] = EMAIL_RECIPIENT
    body_lines = [
        f"The following staff members were present in the Quality report '{pdf_filename}' but could not be found in Strapi.",
        "As a result, their Quality records were not linked to a staff profile.",
        "\nPlease review and add them to Strapi if necessary:",
        "-" * 40
    ]
    for staff in unfound_staff_list:
        body_lines.append(f"  - Name: {staff['name']}, Email: {staff['email']}")
    body_lines.append("-" * 40)
    body_lines.append("\nThis is an automated message from the Quality Sync Script.")
    msg.set_content("\n".join(body_lines))
    try:
        with smtplib.SMTP(SMTP_SERVER, SMTP_PORT, timeout=30) as server:
            server.starttls()
            server.login(SMTP_USER, SMTP_PASSWORD)
            server.send_message(msg)
        print("✅ Email notification sent successfully.")
    except Exception as e:
        print(f"❌ An unexpected error occurred while sending the email. Error: {e}")


def find_latest_pdf(folder_path):
    """Finds the most recent PDF file in the folder."""
    try:
        files = [os.path.join(folder_path, f) for f in os.listdir(folder_path) if f.lower().endswith('.pdf')]
        if not files:
            return None
        return max(files, key=os.path.getmtime)
    except FileNotFoundError:
        print(f"Error: The import folder does not exist: '{folder_path}'")
        return None


def format_date_string(date_str):
    """Converts a 'Sep 16, 2025...' string to 'YYYY-MM-DD' format."""
    if not date_str or not isinstance(date_str, str):
        return None
    try:
        date_part = date_str.strip().split(' ')[0:3]
        dt_object = datetime.datetime.strptime(" ".join(date_part), '%b %d, %Y')
        return dt_object.strftime('%Y-%m-%d')
    except (ValueError, IndexError):
        print(f"Warning: Could not parse date '{date_str}'.")
        return None


def process_quality_pdf(pdf_path):
    """
    Reads a Quality PDF, finds staff, and creates data in the 'qualities' collection.
    """
    if not pdf_path or not os.path.exists(pdf_path):
        print("No new Quality PDF file found to process.")
        return

    pdf_filename = os.path.basename(pdf_path)
    print(f"Processing Quality report file: {pdf_filename}")

    should_delete_file = False
    unfound_staff = []

    try:
        items = []
        with pdfplumber.open(pdf_path) as pdf:
            page = pdf.pages[0]
            table_data = page.extract_table()
            if not table_data or len(table_data) < 2:
                print("No table data found in PDF. Cleaning up.")
                should_delete_file = True
                return
            
            headers = ["Full Name", "Contact Start Time", "Email", "Total Score"]
            last_agent_name = ""
            last_email = ""
            last_contact_time = ""

            for row in table_data[1:]:
                if not any(row): continue
                current_name = (row[0] or "").strip()
                current_contact_time = (row[1] or "").strip() # <--- NEW LINE
                current_email = (row[2] or "").strip()

                if current_name:
                    last_agent_name = current_name
                else:
                    row[0] = last_agent_name 

                # --- NEW LOGIC BLOCK FOR CONTACT START TIME ---
                if current_contact_time:
                    last_contact_time = current_contact_time
                else:
                    row[1] = last_contact_time
                # ----------------------------------------------
                
                if current_email:
                    last_email = current_email
                else:
                    row[2] = last_email

                split_cells = [cell.split('\n') if cell else [''] for cell in row]
                max_len = max(len(s) for s in split_cells)
                padded_cells = [s + [''] * (max_len - len(s)) for s in split_cells]
                unmangled_rows = list(zip(*padded_cells))
                
                for new_row in unmangled_rows:
                    if new_row[0] and new_row[0].strip():
                            items.append(dict(zip(headers, new_row)))
        
        if not items:
            print("PDF table was empty after processing. Cleaning up.")
            should_delete_file = True
            return

        print(f"Found {len(items)} records in the PDF. Syncing with Strapi API...")

        headers_api = {
            "Authorization": f"Bearer {STRAPI_API_TOKEN}",
            "Content-Type": "application/json"
        }
        created_count = 0
        skipped_count = 0

        for item in items:
            agent_name = item.get("Full Name", "").strip()
            date_val = format_date_string(item.get("Contact Start Time"))
            person_email = item.get("Email", "").replace(" ", "").strip().lower()

            if not all([agent_name, date_val, person_email]):
                print(f"Warning: Skipping record due to missing Name, Date, or Email: {item}")
                skipped_count += 1
                continue
            
            print(f"\n--- Processing Quality for: {agent_name} on {date_val} ---")

            # Step 1: Find Staff
            staff_id = None
            staff_find_url = f"{STRAPI_URL}/staffs?filters[email][$eqi]={person_email}"
            # --- Apply VERIFY_SSL ---
            staff_response = requests.get(staff_find_url, headers=headers_api, verify=VERIFY_SSL)
            staff_response.raise_for_status()
            staff_data = staff_response.json().get("data", [])
            
            if staff_data:
                staff_id = staff_data[0]['id']
                print(f"  -> Found Staff ID: {staff_id}")
            else:
                print(f"  -> ⚠️  Warning: Staff member not found.")
                unfound_staff.append({"name": agent_name, "email": person_email})

            # Step 2: Prepare Payload
            total_score_value = None
            score_str = item.get("Total Score", "").strip().replace('%', '')
            if score_str:
                try:
                    total_score_value = int(float(score_str))
                except (ValueError, TypeError):
                    total_score_value = None

            api_data = {
                "date": date_val,
                "agentname": agent_name,
                "email": person_email,
                "totalscore": total_score_value,
                "staff": staff_id
            }
            api_payload = {"data": {k: v for k, v in api_data.items() if v is not None}}

            # =================== MODIFICATION START ===================
            # Step 3: Always create a new Quality Record
            print(f"  -> Creating new entry...")
            create_url = f"{STRAPI_URL}/qualities"
            # --- Apply VERIFY_SSL ---
            response = requests.post(create_url, headers=headers_api, data=json.dumps(api_payload), verify=VERIFY_SSL)
            # =================== MODIFICATION END =====================
            
            response.raise_for_status()
            created_count += 1

        print(f"\n✅ Sync complete. Created: {created_count}, Skipped: {skipped_count}.")
        should_delete_file = True

    except requests.exceptions.HTTPError as e:
        print(f"\n❌ FAILED: An API error occurred.")
        print(f"    Status Code: {e.response.status_code}")
        print(f"    Response: {e.response.text}")
        send_script_error_email(str(e), traceback.format_exc(), pdf_filename)
    except Exception as e:
        print(f"\n❌ FAILED: An unexpected script error occurred: {e}")
        send_script_error_email(str(e), traceback.format_exc(), pdf_filename)
    finally:
        if unfound_staff:
            send_staff_not_found_email(unfound_staff, pdf_filename)
        if should_delete_file and os.path.exists(pdf_path):
            os.remove(pdf_path)
            print(f"\nProcessed and removed local file: {pdf_filename}")
            
if __name__ == "__main__":
    print(f"\n[{datetime.datetime.now()}] Starting Quality report sync process...")
    latest_file = find_latest_pdf(IMPORT_FOLDER)
    process_quality_pdf(latest_file)
    print("Quality report process finished.")
