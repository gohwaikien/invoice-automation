import base64
import os
import pickle
import requests
from pathlib import Path
from datetime import datetime
from email.utils import parsedate_to_datetime

from google.auth.transport.requests import Request
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

from notify import notify

# === GOOGLE & NOTION CONFIG ===
DOWNLOAD_DIR = Path("./downloads")
GDRIVE_FOLDER_ID = os.environ["GDRIVE_FOLDER_ID"]
NOTION_TOKEN = os.environ["NOTION_TOKEN"]
NOTION_DATABASE_ID = os.environ["NOTION_DATABASE_ID"]
SCOPES = [
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/drive.file",
]
CREDENTIALS_FILE = "credentials.json"
TOKEN_FILE = "token.pickle"

# === FLOWS ===
FLOWS = [
    {
        "name": "Digi",
        "subject": "Your Latest CelcomDigi Bill",
        "file_prefix": "Digi",
        "task_prefix": "Pay Digi Bill",
    },
    {
        "name": "Unifi",
        "subject": "Your unifi Biz bill for",
        "file_prefix": "Unifi",
        "task_prefix": "Pay Unifi Bill",
    },
    {
        "name": "AirSelangor",
        "subject": "Bil air anda no. 8842998492",
        "file_prefix": "AirSelangor",
        "task_prefix": "Pay AirSelangor Bill",
    },
    {
        "name": "TNB",
        "subject": "Bil Elektrik Anda bagi Akaun 210244307701",
        "file_prefix": "TNB",
        "task_prefix": "Pay TNB Bill",
    },
]
PROCESSED_LABEL = "invoice-processed"
# ==============


def authenticate():
    creds = None
    if Path(TOKEN_FILE).exists():
        with open(TOKEN_FILE, "rb") as f:
            creds = pickle.load(f)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file(CREDENTIALS_FILE, SCOPES)
            creds = flow.run_local_server(port=0)
        with open(TOKEN_FILE, "wb") as f:
            pickle.dump(creds, f)
    gmail = build("gmail", "v1", credentials=creds)
    drive = build("drive", "v3", credentials=creds)
    return gmail, drive


def get_or_create_label(gmail, label_name):
    labels = gmail.users().labels().list(userId="me").execute().get("labels", [])
    for label in labels:
        if label["name"].lower() == label_name.lower():
            return label["id"]
    created = gmail.users().labels().create(
        userId="me",
        body={
            "name": label_name,
            "labelListVisibility": "labelShow",
            "messageListVisibility": "show",
        }
    ).execute()
    print(f"  Created Gmail label: '{label_name}'")
    return created["id"]


def get_email_date(msg):
    headers = msg["payload"]["headers"]
    for h in headers:
        if h["name"] == "Date":
            try:
                dt = parsedate_to_datetime(h["value"])
                return dt.strftime("%Y-%m-%d")
            except Exception:
                pass
    return datetime.today().strftime("%Y-%m-%d")


def download_pdf_attachments(gmail, msg, email_date, file_prefix):
    downloaded = []
    parts = msg["payload"].get("parts", [])
    for part in parts:
        filename = part.get("filename", "")
        mime_type = part.get("mimeType", "")
        if mime_type == "application/pdf" or filename.lower().endswith(".pdf"):
            attachment_id = part["body"].get("attachmentId")
            if not attachment_id:
                continue
            attachment = gmail.users().messages().attachments().get(
                userId="me", messageId=msg["id"], id=attachment_id
            ).execute()
            data = base64.urlsafe_b64decode(attachment["data"])
            month_year = datetime.strptime(email_date, "%Y-%m-%d").strftime("%B_%Y")
            output_name = f"{file_prefix}_{month_year}.pdf"
            output_path = DOWNLOAD_DIR / output_name
            with open(output_path, "wb") as f:
                f.write(data)
            print(f"  Downloaded: {output_name}")
            downloaded.append((output_path, month_year))
    return downloaded


def upload_to_gdrive(drive, file_path):
    media = MediaFileUpload(str(file_path), mimetype="application/pdf")

    # Check if file already exists in the folder
    query = f"name='{file_path.name}' and '{GDRIVE_FOLDER_ID}' in parents and trashed=false"
    existing = drive.files().list(q=query, fields="files(id, name)").execute().get("files", [])

    if existing:
        file_id = existing[0]["id"]
        updated = drive.files().update(
            fileId=file_id, media_body=media, fields="id, name"
        ).execute()
        print(f"  Overwritten in GDrive: {updated['name']} (id: {updated['id']})")
        return updated["id"]
    else:
        file_metadata = {"name": file_path.name, "parents": [GDRIVE_FOLDER_ID]}
        uploaded = drive.files().create(
            body=file_metadata, media_body=media, fields="id, name"
        ).execute()
        print(f"  Uploaded to GDrive: {uploaded['name']} (id: {uploaded['id']})")
        return uploaded["id"]


def create_notion_todo(file_name, month_year, task_prefix, drive_file_id=None):
    title = f"{task_prefix} - {month_year.replace('_', ' ')}"
    headers = {
        "Authorization": f"Bearer {NOTION_TOKEN}",
        "Content-Type": "application/json",
        "Notion-Version": "2022-06-28",
    }
    payload = {
        "parent": {"database_id": NOTION_DATABASE_ID},
        "properties": {
            "Task": {"title": [{"text": {"content": title}}]},
            "Status": {"status": {"name": "To-do"}},
            "Tags": {"multi_select": [{"name": "Bills"}]},
            "Notes": {"rich_text": [{"text": {"content": f"Invoice file: {file_name}"}}]},
        },
    }
    if drive_file_id:
        drive_url = f"https://drive.google.com/file/d/{drive_file_id}/view"
        payload["children"] = [
            {
                "object": "block",
                "type": "file",
                "file": {
                    "type": "external",
                    "external": {"url": drive_url},
                    "name": file_name,
                },
            }
        ]
    resp = requests.post("https://api.notion.com/v1/pages", headers=headers, json=payload)
    if resp.status_code == 200:
        print(f"  Notion TODO created: '{title}'")
    else:
        print(f"  Notion error: {resp.status_code} - {resp.text}")


def apply_label(gmail, msg_id, label_id):
    gmail.users().messages().modify(
        userId="me", id=msg_id, body={"addLabelIds": [label_id]}
    ).execute()


def run_flow(gmail, drive, flow):
    print(f"\n{'='*40}")
    print(f"Running flow: {flow['name']}")
    print(f"{'='*40}")

    label_id = get_or_create_label(gmail, PROCESSED_LABEL)

    query = f'subject:"{flow["subject"]}" has:attachment -label:{PROCESSED_LABEL} after:2026/01/01'
    results = gmail.users().messages().list(userId="me", q=query).execute()
    messages = results.get("messages", [])

    if not messages:
        print("No new invoices found.")
        return 0

    print(f"Found {len(messages)} new invoice email(s).")

    for msg_ref in messages:
        msg_id = msg_ref["id"]
        msg = gmail.users().messages().get(userId="me", id=msg_id, format="full").execute()

        email_date = get_email_date(msg)
        print(f"\nProcessing email from {email_date} (id: {msg_id})")

        downloaded = download_pdf_attachments(gmail, msg, email_date, flow["file_prefix"])

        month_year = datetime.strptime(email_date, "%Y-%m-%d").strftime("%B_%Y")
        file_name = f"{flow['file_prefix']}_{month_year}.pdf"

        drive_file_id = None
        if downloaded:
            for file_path, month_year in downloaded:
                drive_file_id = upload_to_gdrive(drive, file_path)
        else:
            print("  No PDF attachment — skipping GDrive upload.")

        create_notion_todo(file_name, month_year, flow["task_prefix"], drive_file_id)
        apply_label(gmail, msg_id, label_id)
        print(f"  Labelled as '{PROCESSED_LABEL}'")

    return len(messages)


def fetch_invoices():
    DOWNLOAD_DIR.mkdir(exist_ok=True)
    gmail, drive = authenticate()
    processed = []
    for flow in FLOWS:
        count = run_flow(gmail, drive, flow)
        if count:
            processed.append(flow["name"])
    print(f"\nAll flows completed.")
    if processed:
        today = datetime.today().strftime("%-d %B %Y")
        message = f"Invoice Automation ran on {today}\nNew invoices found: {', '.join(processed)}"
        notify(message, title="Invoice Automation")


if __name__ == "__main__":
    fetch_invoices()
