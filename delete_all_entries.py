import requests
import json

# --- CONFIGURATION ---
# The new full URL you want to use
URL_TO_FETCH = "http://localhost:1337/api/staffs?pagination[pageSize]=1000"
STRAPI_API_TOKEN = "98e3bbe926434afe10e7c70aec2d30de5a58ba208e0192ac1490dd9c9d38f9f0af20b57c9a9f0143d01bb307d56ace9471383fbfdc16e3c8a7c3b724437fc3cb678fc0458667659c73b4ad7b7d8f4502a34132f9b5fdbfd5428ff47c886e620b4779d5c9fde7fb24fd6f6c084aefa9d836df75a84c87dcd99d6ec55218519e81"  # Paste your full-access token here
# ---------------------

# The headers for the request
headers = {"Authorization": f"Bearer {STRAPI_API_TOKEN}"}

print(f"▶️  Fetching data from: '{URL_TO_FETCH}'...")

try:
    # Make the GET request to the specified URL
    response = requests.get(URL_TO_FETCH, headers=headers)
    response.raise_for_status()  # This will raise an error for bad status codes (4xx or 5xx)
    
    # Pretty-print the JSON response
    print("\n✅ SUCCESS: API responded with status code 200 (OK)")
    print("----------------------------------------------------")
    print("Response Body:")
    print(json.dumps(response.json(), indent=2))
    print("----------------------------------------------------")

    # Analyze the result
    data = response.json().get("data", [])
    if data:
        print(f"\nCONCLUSION: ✅ Success! Found {len(data)} item(s) in the response.")
    else:
        print("\nCONCLUSION: ⚠️ The request was successful, but no data was returned.")
        print("             This could be because the collection is empty or due to permissions.")

except requests.exceptions.HTTPError as e:
    print(f"\n❌ FAILED: API responded with an error.")
    print(f"   Status Code: {e.response.status_code}")
    print(f"   Response: {e.response.text}")
except requests.exceptions.RequestException as e:
    print(f"\n❌ FAILED: Could not connect to the API.")
    print(f"   Error: {e}")