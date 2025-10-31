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
STRAPI_API_TOKEN = "f4eb9c6341cd44b7c76a361037d5abac1ca6ec2377af4a85ee4e1cb8d9818677a53486972edab7a1619ce634be4cf097abcb453627db877c2a0c7a310b9cd5c90398dc20b12fde49e5c0f24e9f29876312bbb38c24a5e51d1e94e3080e4df83a7265743b6a2995cbe7dffabb9083bab51cb5cff5ecf41e9510392e8ab972c48d"
IMPORT_FOLDER = r"C:\Users\svchd\OneDrive - Loves\Attachments\Calabrio\WFM" # Folder to look for WFM PDFs

# --- NEW: SSL Verification Bypass ---
# Set to 'False' if you encounter SSLError (e.g., behind a corporate proxy/firewall
# performing SSL inspection). Set to 'True' for security if possible.
VERIFY_SSL = False # <-- Set this to False to fix your current error.

# --- Email Alert Configuration ---
SMTP_SERVER = "smtp-mail.outlook.com"
SMTP_PORT = 587
SMTP_USER = "svchda@outlook.com"
SMTP_PASSWORD = "Robana#!!" # Consider using environment variables for sensitive data
EMAIL_SENDER = "svchda@outlook.com"
EMAIL_RECIPIENT = "clayton.wingfield@loves.com"
# ==============================================================================


def send_script_error_email(error_message, traceback_str, pdf_filename):
    """Sends an email notification when the script encounters a critical error."""
    print(f"\nSending error email notification for file: {pdf_filename}...")
    msg = EmailMessage()
    msg['Subject'] = f"CRITICAL ERROR: WFM Sync Script Failed for file: {pdf_filename}"
    msg['From'] = EMAIL_SENDER
    msg['To'] = EMAIL_RECIPIENT
    body = f"""The WFM data synchronization script encountered a critical error while processing '{pdf_filename}'.
The script has been halted, and the file has not been deleted.

Please review the error details below:
------------------------------------------------------------
Error Message: {error_message}
------------------------------------------------------------
Full Traceback:
{traceback_str}
------------------------------------------------------------

This is an automated message from the WFM Sync Script."""
    msg.set_content(body)
    try:
        # Note: This block might still fail due to network blocking (port 587 timeout)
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
    msg['Subject'] = f"ALERT: Staff Not Found in WFM Sync from file: {pdf_filename}"
    msg['From'] = EMAIL_SENDER
    msg['To'] = EMAIL_RECIPIENT
    body_lines = [
        f"The following staff members were present in the WFM report '{pdf_filename}' but could not be found in Strapi.",
        "As a result, their WFM records were not linked to a staff profile.",
        "\nPlease review and add them to Strapi if necessary:",
        "-" * 40
    ]
    for staff in unfound_staff_list:
        body_lines.append(f"  - Name: {staff['name']}, Email: {staff['email']}")
    body_lines.append("-" * 40)
    body_lines.append("\nThis is an automated message from the WFM Sync Script.")
    msg.set_content("\n".join(body_lines))
    try:
        # Note: This block might still fail due to network blocking (port 587 timeout)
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
    """Converts a 'Sep 16, 2025' string to 'YYYY-MM-DD' format."""
    if not date_str or not isinstance(date_str, str):
        return None
    try:
        dt_object = datetime.datetime.strptime(date_str.strip(), '%b %d, %Y')
        return dt_object.strftime('%Y-%m-%d')
    except ValueError:
        print(f"Warning: Could not parse date '{date_str}'.")
        return None

def process_wfm_pdf(pdf_path):
    """
    Reads a WFM PDF, finds related staff, and creates data in the 'wfms' collection.
    """
    if not pdf_path or not os.path.exists(pdf_path):
        print("No new WFM PDF file found to process.")
        return

    pdf_filename = os.path.basename(pdf_path)
    print(f"Processing WFM report file: {pdf_filename}")

    should_delete_file = False
    unfound_staff = []

    try:
        items = []
        with pdfplumber.open(pdf_path) as pdf:
            page = pdf.pages[0]
            table_data = page.extract_table()
            if not table_data or len(table_data) < 2:
                print("No table data found in the PDF. Cleaning up.")
                should_delete_file = True
                return
            
            pdf_headers = ["Team Name", "Person Name", "Shift Start Date", "Person Email", "Adherence (%)"]
            for row in table_data[1:]:
                cleaned_row = [cell.replace('\n', ' ') if cell else "" for cell in row]
                items.append(dict(zip(pdf_headers, cleaned_row)))
            
        if not items:
            print("PDF table was empty after processing. Cleaning up.")
            should_delete_file = True
            return

        print(f"Found {len(items)} rows in the PDF. Syncing with Strapi API...")

        headers = {
            "Authorization": f"Bearer {STRAPI_API_TOKEN}",
            "Content-Type": "application/json"
        }
        created_count = 0
        skipped_count = 0

        for item in items:
            agent_name = item.get("Person Name", "").strip()
            date_val = format_date_string(item.get("Shift Start Date"))
            person_email = item.get("Person Email", "").strip().lower()

            if not all([agent_name, date_val, person_email]):
                print(f"Warning: Skipping record due to missing Name, Date, or Email: {item}")
                skipped_count += 1
                continue
            
            print(f"\n--- Processing WFM for: {agent_name} on {date_val} ---")

            # Step 1: Find Staff
            staff_id = None
            staff_find_url = f"{STRAPI_URL}/staffs?filters[email][$eqi]={person_email}"
            
            # --- APPLY VERIFY_SSL HERE ---
            staff_response = requests.get(staff_find_url, headers=headers, verify=VERIFY_SSL)
            staff_response.raise_for_status()
            staff_data = staff_response.json().get("data", [])
            
            if staff_data:
                staff_id = staff_data[0]['id']
                print(f"  -> Found Staff ID: {staff_id}")
            else:
                print(f"  -> ⚠️  Warning: Staff member not found.")
                unfound_staff.append({"name": agent_name, "email": person_email})

            # Step 2: Prepare Payload
            adherence_value = None
            adherence_str = item.get("Adherence (%)", "").strip()
            if adherence_str:
                try:
                    # Assuming adherence is a float like '0.90' and needs to be stored as an integer percentage (90)
                    percentage = float(adherence_str) * 100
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
            # Step 3: Always create a new WFM Record
            print(f"  -> Creating new entry...")
            create_url = f"{STRAPI_URL}/wfms"
            
            # --- APPLY VERIFY_SSL HERE ---
            response = requests.post(create_url, headers=headers, data=json.dumps(api_payload), verify=VERIFY_SSL)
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
    print(f"\n[{datetime.datetime.now()}] Starting WFM report sync process...")
    latest_file = find_latest_pdf(IMPORT_FOLDER)
    process_wfm_pdf(latest_file)
    print("WFM report process finished.")
