import requests

NTFY_TOPIC = "https://ntfy.sh/notion-wk0720"


def notify(message: str, title: str = "Notion", priority: str = "default"):
    """Send a push notification to your phone via ntfy.sh."""
    requests.post(
        NTFY_TOPIC,
        data=message.encode("utf-8"),
        headers={
            "Title": title,
            "Priority": priority,  # min, low, default, high, urgent
        },
    )


if __name__ == "__main__":
    notify("Test notification from invoice automation", title="Test")
    print("Notification sent.")
