import requests
import json

# --- CONFIGURATION ---
# The new full URL you want to use
URL_TO_FETCH = "http://localhost:1337/api/staffs?pagination[pageSize]=1000"
STRAPI_API_TOKEN = "f4eb9c6341cd44b7c76a361037d5abac1ca6ec2377af4a85ee4e1cb8d9818677a53486972edab7a1619ce634be4cf097abcb453627db877c2a0c7a310b9cd5c90398dc20b12fde49e5c0f24e9f29876312bbb38c24a5e51d1e94e3080e4df83a7265743b6a2995cbe7dffabb9083bab51cb5cff5ecf41e9510392e8ab972c48d"  # Paste your full-access token here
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