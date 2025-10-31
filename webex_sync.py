import os
import requests
import datetime
import csv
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
IMPORT_FOLDER = r"C:\Users\svchd\OneDrive - Loves\Attachments\Webex"

# --- NEW: SSL Verification Bypass ---
# Set to 'False' if you encounter SSLError (e.g., behind a corporate proxy/firewall
# performing SSL inspection). Set to 'True' for security if possible.
VERIFY_SSL = False 

# --- Email Alert Configuration ---
SMTP_SERVER = "smtp-mail.outlook.com"
SMTP_PORT = 587
SMTP_USER = "svchda@outlook.com"
SMTP_PASSWORD = "Robana#!!" # Consider using environment variables for sensitive data
EMAIL_SENDER = "svchda@outlook.com"
EMAIL_RECIPIENT = "clayton.wingfield@loves.com"
# ==============================================================================


def send_script_error_email(error_message, traceback_str, csv_filename):
    """Sends an email notification when the script encounters a critical error."""
    print(f"\nSending error email notification for file: {csv_filename}...")

    msg = EmailMessage()
    msg['Subject'] = f"CRITICAL ERROR: Webex Sync Script Failed for file: {csv_filename}"
    msg['From'] = EMAIL_SENDER
    msg['To'] = EMAIL_RECIPIENT

    body_lines = [
        f"The Webex data synchronization script encountered a critical error while processing '{csv_filename}'.",
        "The script has been halted, and the file has not been deleted.",
        "\nPlease review the error details below:",
        "-" * 60,
        f"Error Message: {error_message}",
        "-" * 60,
        "Full Traceback:",
        traceback_str,
        "-" * 60,
        "\nThis is an automated message from the Webex Sync Script."
    ]

    msg.set_content("\n".join(body_lines))

    try:
        # Note: This block might still fail due to network blocking (port 587 timeout)
        with smtplib.SMTP(SMTP_SERVER, SMTP_PORT, timeout=30) as server:
            server.starttls()
            server.login(SMTP_USER, SMTP_PASSWORD)
            server.send_message(msg)
        print("✅ Error email notification sent successfully.")
    except Exception as e:
        print(f"❌ An unexpected error occurred while sending the failure email. Error: {e}")


def send_staff_not_found_email(unfound_staff_list, csv_filename):
    """Sends an email notification about staff members not found in Strapi."""
    if not unfound_staff_list:
        return

    print(f"\nSending email notification for {len(unfound_staff_list)} unfound staff member(s)...")

    msg = EmailMessage()
    msg['Subject'] = f"ALERT: Staff Not Found in Webex Sync from file: {csv_filename}"
    msg['From'] = EMAIL_SENDER
    msg['To'] = EMAIL_RECIPIENT

    body_lines = [
        f"The following staff members were present in the Webex report '{csv_filename}' but could not be found in Strapi.",
        "As a result, their Webex records were not linked to a staff profile.",
        "\nPlease review and add them to Strapi if necessary:",
        "-" * 40
    ]

    for staff in unfound_staff_list:
        body_lines.append(f"  - Name: {staff['name']}, Email: {staff['email']}")

    body_lines.append("-" * 40)
    body_lines.append("\nThis is an automated message from the Webex Sync Script.")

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


def find_latest_csv(folder_path):
    """Finds the most recent CSV file in the folder."""
    try:
        files = [os.path.join(folder_path, f) for f in os.listdir(folder_path) if f.lower().endswith('.csv')]
        if not files:
            return None
        return max(files, key=os.path.getmtime)
    except FileNotFoundError:
        print(f"Error: The import folder does not exist: '{folder_path}'")
        return None


def format_date_string(date_str):
    """Converts a 'MM/DD/YY' string to 'YYYY-MM-DD' format."""
    if not date_str or not isinstance(date_str, str):
        return None
    try:
        # Assuming the year '25' means '2025'.
        dt_object = datetime.datetime.strptime(date_str.strip(), '%m/%d/%y')
        return dt_object.strftime('%Y-%m-%d')
    except ValueError:
        print(f"Warning: Could not parse date '{date_str}'.")
        return None


def process_webex_csv(csv_path):
    """
    Reads a Webex CSV report, and upserts the data into the 'webexes' collection in Strapi.
    Sends an email alert if the script fails.
    """
    if not csv_path or not os.path.exists(csv_path):
        print("No new Webex CSV file found to process.")
        return

    csv_filename = os.path.basename(csv_path)
    print(f"Processing Webex report file: {csv_filename}")
    
    should_delete_file = False
    unfound_staff = []
    
    try:
        items = []
        with open(csv_path, mode='r', encoding='utf-8-sig') as infile:
            next(infile)
            next(infile)
            reader = csv.DictReader(infile)
            items = list(reader)

        if not items:
            print("CSV file is empty or contains no data rows. Cleaning up.")
            should_delete_file = True
            return

        print(f"Found {len(items)} rows in the CSV. Syncing with Strapi API...")

        headers = {
            "Authorization": f"Bearer {STRAPI_API_TOKEN}",
            "Content-Type": "application/json"
        }
        upserted_count = 0
        skipped_count = 0

        for item in items:
            date_val = format_date_string(item.get("Interval"))
            agent_name = item.get("Agent Name", "").strip()
            agent_login = item.get("Agent Login", "").strip().lower()

            if not agent_name or not date_val or not agent_login:
                print(f"Warning: Skipping record due to missing Name, Date, or Email: {item}")
                skipped_count += 1
                continue

            print(f"\n--- Processing Webex for: {agent_name} on {date_val} ---")
            
            # --- Step 1: Find the corresponding Staff member by email ---
            staff_id = None
            try:
                print(f"  -> Looking for Staff member with email: {agent_login}")
                staff_find_url = f"{STRAPI_URL}/staffs?filters[email][$eqi]={agent_login}"
                # Apply VERIFY_SSL
                staff_response = requests.get(staff_find_url, headers=headers, verify=VERIFY_SSL)
                staff_response.raise_for_status()
                staff_data = staff_response.json().get("data", [])
                
                if staff_data:
                    staff_id = staff_data[0]['id']
                    print(f"      ✅ Found Staff ID: {staff_id}")
                else:
                    print(f"      ⚠️  Warning: Staff member not found. Webex record will not be linked.")
                    unfound_staff.append({"name": agent_name, "email": agent_login})
            except requests.exceptions.RequestException as e:
                print(f"      ❌ Error looking up staff member: {e}")

            # --- Step 2: Prepare the data payload (with 0 -> null conversion) ---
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
                print(f"  -> ⚠️  Skipping record for {agent_name} due to data conversion error: {e}")
                skipped_count += 1
                continue

            # --- Step 3: Upsert the Webex record ---
            find_params = {
                "filters[agentname][$eqi]": agent_name,
                "filters[date][$eq]": date_val
            }
            # Apply VERIFY_SSL
            find_response = requests.get(f"{STRAPI_URL}/webexes", headers=headers, params=find_params, verify=VERIFY_SSL)
            find_response.raise_for_status()
            existing_data = find_response.json().get("data", [])

            if existing_data:
                record_id = existing_data[0]['id']
                print(f"  -> Found existing record ID {record_id}. Updating...")
                update_url = f"{STRAPI_URL}/webexes/{record_id}"
                # Apply VERIFY_SSL
                response = requests.put(update_url, headers=headers, data=json.dumps(api_payload), verify=VERIFY_SSL)
            else:
                print(f"  -> No record found. Creating new entry...")
                create_url = f"{STRAPI_URL}/webexes"
                # Apply VERIFY_SSL
                response = requests.post(create_url, headers=headers, data=json.dumps(api_payload), verify=VERIFY_SSL)

            response.raise_for_status()
            upserted_count += 1

        print(f"\n✅ Sync complete. Processed: {upserted_count}, Skipped: {skipped_count}.")
        should_delete_file = True

    except requests.exceptions.HTTPError as e:
        print(f"\n❌ FAILED: An API error occurred.")
        print(f"    Status Code: {e.response.status_code}")
        print(f"    Response: {e.response.text}")
        send_script_error_email(str(e), traceback.format_exc(), csv_filename)
    except Exception as e:
        print(f"\n❌ FAILED: An unexpected script error occurred: {e}")
        send_script_error_email(str(e), traceback.format_exc(), csv_filename)
    finally:
        if unfound_staff:
            send_staff_not_found_email(unfound_staff, csv_filename)
        if should_delete_file and os.path.exists(csv_path):
            os.remove(csv_path)
            print(f"Processed and removed local file: {csv_filename}")

if __name__ == "__main__":
    print(f"\n[{datetime.datetime.now()}] Starting Webex report sync process...")
    latest_file = find_latest_csv(IMPORT_FOLDER)
    process_webex_csv(latest_file)
    print("Webex report process finished.")
