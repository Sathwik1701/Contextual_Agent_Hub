"""Live UTC and local date/time context builder for real-time LLM awareness."""

from datetime import datetime, timezone


def build_live_time_context() -> str:
    """Returns a formatted current UTC and local timestamp anchor for LLM system prompts."""
    now_utc = datetime.now(timezone.utc)
    now_local = datetime.now().astimezone()
    tz_label = now_local.tzname() or "Local"
    return (
        "LIVE CLOCK CONTEXT: "
        f"Current UTC time is {now_utc.strftime('%Y-%m-%d %H:%M:%S UTC (%A)')}. "
        f"Local server time is {now_local.strftime('%Y-%m-%d %H:%M:%S')} {tz_label} ({now_local.strftime('%z')}). "
        "Anchor all time-sensitive reasoning ('today', 'latest', 'this week', 'current', 'recent') strictly to this live date and time."
    )
