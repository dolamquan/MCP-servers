from __future__ import annotations

from datetime import datetime, timedelta, time
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from mcp.server.fastmcp import FastMCP

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build


mcp = FastMCP("google-calendar-mcp")

BASE_DIR = Path(__file__).parent
CREDENTIALS_FILE = BASE_DIR / "credentials.json"
TOKEN_FILE = BASE_DIR / "token.json"

SCOPES = ["https://www.googleapis.com/auth/calendar"]

DEFAULT_TIMEZONE = "America/Los_Angeles"
DEFAULT_CALENDAR_ID = "primary"


def get_calendar_service():
    """
    Create and return an authenticated Google Calendar API service.
    First run opens a browser for OAuth login.
    Later runs reuse token.json.
    """
    creds = None

    if TOKEN_FILE.exists():
        creds = Credentials.from_authorized_user_file(str(TOKEN_FILE), SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not CREDENTIALS_FILE.exists():
                raise FileNotFoundError(
                    "Missing credentials.json. Download it from Google Cloud Console "
                    "and place it beside server.py."
                )

            flow = InstalledAppFlow.from_client_secrets_file(
                str(CREDENTIALS_FILE),
                SCOPES,
            )
            creds = flow.run_local_server(port=0)

        TOKEN_FILE.write_text(creds.to_json())

    return build("calendar", "v3", credentials=creds)


def local_datetime(
    date: str,
    clock_time: str,
    timezone: str = DEFAULT_TIMEZONE,
) -> datetime:
    """
    Convert YYYY-MM-DD + HH:MM into timezone-aware datetime.
    """
    tz = ZoneInfo(timezone)
    raw = datetime.strptime(f"{date} {clock_time}", "%Y-%m-%d %H:%M")
    return raw.replace(tzinfo=tz)


def day_bounds(date: str, timezone: str = DEFAULT_TIMEZONE) -> tuple[datetime, datetime]:
    """
    Return start and end datetime for a given date.
    """
    tz = ZoneInfo(timezone)
    day = datetime.strptime(date, "%Y-%m-%d").date()
    start = datetime.combine(day, time.min).replace(tzinfo=tz)
    end = start + timedelta(days=1)
    return start, end


def simplify_event(event: dict[str, Any]) -> dict[str, Any]:
    """
    Convert a Google Calendar event into a cleaner shape for the agent.
    """
    start = event.get("start", {})
    end = event.get("end", {})

    return {
        "id": event.get("id"),
        "title": event.get("summary", "Untitled event"),
        "start": start.get("dateTime") or start.get("date"),
        "end": end.get("dateTime") or end.get("date"),
        "location": event.get("location", ""),
        "description": event.get("description", ""),
        "html_link": event.get("htmlLink", ""),
    }


@mcp.tool()
def list_events(
    date: str,
    max_results: int = 10,
    timezone: str = DEFAULT_TIMEZONE,
    calendar_id: str = DEFAULT_CALENDAR_ID,
) -> list[dict[str, Any]]:
    """
    List calendar events for a specific date.

    Args:
        date: Date in YYYY-MM-DD format.
        max_results: Maximum number of events to return.
        timezone: IANA timezone, e.g. America/Los_Angeles.
        calendar_id: Usually "primary".
    """
    service = get_calendar_service()

    start, end = day_bounds(date, timezone)

    result = (
        service.events()
        .list(
            calendarId=calendar_id,
            timeMin=start.isoformat(),
            timeMax=end.isoformat(),
            maxResults=max_results,
            singleEvents=True,
            orderBy="startTime",
        )
        .execute()
    )

    events = result.get("items", [])
    return [simplify_event(event) for event in events]


@mcp.tool()
def check_availability(
    date: str,
    start_time: str,
    end_time: str,
    timezone: str = DEFAULT_TIMEZONE,
    calendar_id: str = DEFAULT_CALENDAR_ID,
) -> dict[str, Any]:
    """
    Check whether the user is free during a specific time window.

    Args:
        date: Date in YYYY-MM-DD format.
        start_time: Start time in HH:MM 24-hour format.
        end_time: End time in HH:MM 24-hour format.
        timezone: IANA timezone.
        calendar_id: Usually "primary".
    """
    service = get_calendar_service()

    start = local_datetime(date, start_time, timezone)
    end = local_datetime(date, end_time, timezone)

    if end <= start:
        return {
            "available": False,
            "error": "end_time must be after start_time.",
        }

    body = {
        "timeMin": start.isoformat(),
        "timeMax": end.isoformat(),
        "timeZone": timezone,
        "items": [{"id": calendar_id}],
    }

    result = service.freebusy().query(body=body).execute()
    busy_blocks = result.get("calendars", {}).get(calendar_id, {}).get("busy", [])

    return {
        "date": date,
        "start_time": start_time,
        "end_time": end_time,
        "timezone": timezone,
        "available": len(busy_blocks) == 0,
        "busy_blocks": busy_blocks,
    }


@mcp.tool()
def create_calendar_event(
    title: str,
    date: str,
    start_time: str,
    end_time: str,
    timezone: str = DEFAULT_TIMEZONE,
    calendar_id: str = DEFAULT_CALENDAR_ID,
    description: str = "",
    location: str = "",
) -> dict[str, Any]:
    """
    Create a Google Calendar event.

    Args:
        title: Event title.
        date: Date in YYYY-MM-DD format.
        start_time: Start time in HH:MM 24-hour format.
        end_time: End time in HH:MM 24-hour format.
        timezone: IANA timezone.
        calendar_id: Usually "primary".
        description: Optional event description.
        location: Optional event location.
    """
    service = get_calendar_service()

    start = local_datetime(date, start_time, timezone)
    end = local_datetime(date, end_time, timezone)

    if end <= start:
        return {
            "created": False,
            "error": "end_time must be after start_time.",
        }

    availability = check_availability(
        date=date,
        start_time=start_time,
        end_time=end_time,
        timezone=timezone,
        calendar_id=calendar_id,
    )

    if not availability.get("available"):
        return {
            "created": False,
            "error": "You already have something scheduled during that time.",
            "busy_blocks": availability.get("busy_blocks", []),
        }

    event_body = {
        "summary": title,
        "description": description,
        "location": location,
        "start": {
            "dateTime": start.isoformat(),
            "timeZone": timezone,
        },
        "end": {
            "dateTime": end.isoformat(),
            "timeZone": timezone,
        },
    }

    created_event = (
        service.events()
        .insert(
            calendarId=calendar_id,
            body=event_body,
        )
        .execute()
    )

    return {
        "created": True,
        "event": simplify_event(created_event),
    }


@mcp.tool()
def find_free_slots(
    date: str,
    duration_minutes: int = 60,
    workday_start: str = "09:00",
    workday_end: str = "18:00",
    timezone: str = DEFAULT_TIMEZONE,
    calendar_id: str = DEFAULT_CALENDAR_ID,
) -> dict[str, Any]:
    """
    Find free time slots on a specific date.

    Args:
        date: Date in YYYY-MM-DD format.
        duration_minutes: Desired meeting length in minutes.
        workday_start: Start of searchable window in HH:MM.
        workday_end: End of searchable window in HH:MM.
        timezone: IANA timezone.
        calendar_id: Usually "primary".
    """
    service = get_calendar_service()

    search_start = local_datetime(date, workday_start, timezone)
    search_end = local_datetime(date, workday_end, timezone)

    if search_end <= search_start:
        return {
            "free_slots": [],
            "error": "workday_end must be after workday_start.",
        }

    result = (
        service.events()
        .list(
            calendarId=calendar_id,
            timeMin=search_start.isoformat(),
            timeMax=search_end.isoformat(),
            singleEvents=True,
            orderBy="startTime",
        )
        .execute()
    )

    events = result.get("items", [])

    busy_ranges = []

    for event in events:
        start_data = event.get("start", {})
        end_data = event.get("end", {})

        if "dateTime" not in start_data or "dateTime" not in end_data:
            continue

        busy_start = datetime.fromisoformat(start_data["dateTime"])
        busy_end = datetime.fromisoformat(end_data["dateTime"])

        busy_ranges.append((busy_start, busy_end))

    busy_ranges.sort(key=lambda item: item[0])

    free_slots = []
    current = search_start
    required_delta = timedelta(minutes=duration_minutes)

    for busy_start, busy_end in busy_ranges:
        if busy_start > current and busy_start - current >= required_delta:
            free_slots.append({
                "start": current.isoformat(),
                "end": busy_start.isoformat(),
            })

        if busy_end > current:
            current = busy_end

    if search_end > current and search_end - current >= required_delta:
        free_slots.append({
            "start": current.isoformat(),
            "end": search_end.isoformat(),
        })

    return {
        "date": date,
        "duration_minutes": duration_minutes,
        "timezone": timezone,
        "free_slots": free_slots,
    }


if __name__ == "__main__":
    mcp.run()