"""One-time Google sign-in. Needs credentials.json (OAuth client, type Desktop app).

Usage: python scripts/authorize_google.py [credentials.json] [token.json]
"""

import sys

from google_auth_oauthlib.flow import InstalledAppFlow

SCOPES = ["https://www.googleapis.com/auth/calendar.events"]


def main() -> None:
    client_file = sys.argv[1] if len(sys.argv) > 1 else "credentials.json"
    token_file = sys.argv[2] if len(sys.argv) > 2 else "token.json"
    flow = InstalledAppFlow.from_client_secrets_file(client_file, SCOPES)
    creds = flow.run_local_server(port=0)
    with open(token_file, "w", encoding="utf-8") as f:
        f.write(creds.to_json())
    print(f"已儲存 {token_file}")


if __name__ == "__main__":
    main()
