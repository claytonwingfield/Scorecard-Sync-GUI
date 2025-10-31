# ==============================================================================
# People_CC Sync Script for Strapi
# ==============================================================================
# This script reads a CSV file containing staff information and syncs it
# with a Strapi collection via its REST API. It updates existing records
# or creates new ones based on the employee's email address.
# ==============================================================================

import os
import csv
import datetime
import sys
import requests
import json

# ==============================================================================
# Part 1: CONFIGURATION
# ==============================================================================
# Folder where the People_CC.csv file is located
IMPORT_FOLDER = r"C:\Users\svchd\OneDrive - Loves\Attachments\People_CC"

# --- Strapi API Configuration ---
# The base URL for your Strapi API
STRAPI_BASE_URL = "https://backend-scorecard.onrender.com/api"
# Your full-access API token
STRAPI_API_TOKEN = "f4eb9c6341cd44b7c76a361037d5abac1ca6ec2377af4a85ee4e1cb8d9818677a53486972edab7a1619ce634be4cf097abcb453627db877c2a0c7a310b9cd5c90398dc20b12fde49e5c0f24e9f29876312bbb38c24a5e51d1e94e3080e4df83a7265743b6a2995cbe7dffabb9083bab51cb5cff5ecf41e9510392e8ab972c48d"

# --- NEW: SSL Verification Bypass ---
# Set to 'False' to bypass SSL verification if you are getting SSLErrors
# due to corporate proxy/firewall SSL inspection.
VERIFY_SSL = False

# Mapping from CSV headers to Strapi API field names
COLUMN_MAPPING = {
    "ManagerName": "teamname",
    "DisplayName": "agentname",
    "Email": "email",
    "Department": "department",
    "JobTitle": "jobtitle",
}
# ==============================================================================


def process_people_cc_csv(csv_path):
    """
    Reads a CSV file and syncs the data to Strapi by creating new entries
    or updating existing ones based on the 'email' field.
    """
    if not csv_path or not os.path.exists(csv_path):
        print(f"❌ No valid People_CC file path provided or file does not exist: '{csv_path}'")
        return

    print(f"▶️  Processing People_CC file: {os.path.basename(csv_path)}")

    try:
        with open(csv_path, mode='r', encoding='utf-8-sig') as infile:
            reader = csv.DictReader(infile)
            items = list(reader)
    except FileNotFoundError:
        print(f"❌ File not found during processing: {csv_path}.")
        return

    if not items:
        print("CSV file is empty. Cleaning up and exiting.")
        os.remove(csv_path)
        return

    print(f"Found {len(items)} rows in the CSV to process.")

    headers = {
        "Authorization": f"Bearer {STRAPI_API_TOKEN}",
        "Content-Type": "application/json"
    }
    
    records_created = 0
    records_updated = 0
    records_skipped = 0

    for index, item in enumerate(items, 1):
        print(f"\n--- Processing row {index} of {len(items)} ---")

        # Define the exact CSV header for the email column
        csv_email_header = "Email" 

        # --- 1. CORRECTLY extract and validate the email using the CSV header ---
        email_val = item.get(csv_email_header)
        if not email_val or not email_val.strip():
            print(f"⚠️  Skipping row {index}: '{csv_email_header}' field is missing or empty.")
            records_skipped += 1
            continue
        
        print(f"Syncing record for: {email_val}")

        # --- 2. CORRECTLY build the data payload ---
        # Iterate through your mapping to build the payload.
        payload_data = {}
        for csv_header, strapi_field in COLUMN_MAPPING.items():
            if csv_header in item:
                payload_data[strapi_field] = item.get(csv_header)
        
        # --- 3. Clean the data as before ---
        department_raw = payload_data.get("department", "")
        payload_data["department"] = "Help Desk" if department_raw == "Help Desk Call Center" else department_raw
        
        job_title_raw = payload_data.get("jobtitle", "")
        payload_data["jobtitle"] = "Help Desk Technician I" if job_title_raw == "Help Desk Tier 1" else job_title_raw
        
        # This is the standard Strapi v4 format
        api_payload = {"data": payload_data}

        # --- 4. Perform API calls ---
        try:
            # FIND: Check if staff member exists by email
            find_url = f"{STRAPI_BASE_URL}/staffs?filters[email][$eq]={email_val}"
            # Added verify=VERIFY_SSL
            response = requests.get(find_url, headers=headers, verify=VERIFY_SSL)
            response.raise_for_status()
            
            existing_entries = response.json().get("data", [])

            if existing_entries:
                staff_id = existing_entries[0]['id']
                print(f"  - Entry exists with ID {staff_id}. Updating...")
                update_url = f"{STRAPI_BASE_URL}/staffs/{staff_id}"
                
                # UPDATE: Apply verify=VERIFY_SSL
                update_response = requests.put(
                    update_url, 
                    headers=headers, 
                    data=json.dumps(api_payload), 
                    verify=VERIFY_SSL
                )
                update_response.raise_for_status()
                
                records_updated += 1
                print(f"  ✅ Successfully updated.")
            else:
                print("  - Entry does not exist. Creating...")
                create_url = f"{STRAPI_BASE_URL}/staffs"

                # CREATE: Apply verify=VERIFY_SSL
                create_response = requests.post(
                    create_url, 
                    headers=headers, 
                    data=json.dumps(api_payload), 
                    verify=VERIFY_SSL
                )
                create_response.raise_for_status()

                records_created += 1
                print(f"  ✅ Successfully created.")

        except requests.exceptions.HTTPError as e:
            print(f"❌ FAILED API call for {email_val}.")
            print(f"  Status Code: {e.response.status_code}")
            print(f"  Response: {e.response.text}")
            records_skipped += 1
        except requests.exceptions.RequestException as e:
            print(f"❌ FAILED to connect to the API for {email_val}.")
            print(f"  Error: {e}")
            records_skipped += 1
            print("\nStopping script due to a critical connection error.")
            return

    # --- Final Summary ---
    print("\n======================================================")
    print("✅ People_CC sync complete.")
    print(f"  - Records Created: {records_created}")
    print(f"  - Records Updated: {records_updated}")
    print(f"  - Records Skipped: {records_skipped}")
    print("======================================================")
    
    try:
        os.remove(csv_path)
        print(f"\n🗑️  Processed and removed local file: {os.path.basename(csv_path)}")
    except OSError as e:
        print(f"⚠️  Could not remove file {csv_path}: {e}")

if __name__ == "__main__":
    print(f"\n[{datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] Starting People_CC sync process...")
    
    file_to_process = None
    # Check if a file path was passed as a command-line argument
    if len(sys.argv) > 1:
        file_to_process = sys.argv[1]
    else:
        # If not, look for the first .csv file in the configured import folder
        try:
            files_in_folder = [f for f in os.listdir(IMPORT_FOLDER) if f.lower().endswith('.csv')]
            if files_in_folder:
                file_to_process = os.path.join(IMPORT_FOLDER, files_in_folder[0])
                print(f"Found file to process: {file_to_process}")
            else:
                 print("No new People_CC export file found to process.")
        except FileNotFoundError:
            print(f"Error: The configured import folder does not exist: {IMPORT_FOLDER}")

    if file_to_process:
        process_people_cc_csv(file_to_process)

    print("People_CC sync process finished.")
