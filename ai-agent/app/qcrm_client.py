"""No-op stand-in for the QCRM client (ASCII-only).

The real client posts call tickets to a separate CRM system and reads confirmed appointments from it.
That system is not part of this repository. The AI works without it: nothing is sent and no appointment
is loaded from the CRM, exactly like the real client when QCRM_BASE_URL is empty.
Same names and signatures as the functions the AI code calls.
"""
TICKET_PATH = ""


def schedule(coro) -> None:
    """The real client fires the coroutine in the background; here it is closed unrun so no warning is raised."""
    coro.close()


async def flush_outbox() -> None:
    return None


async def post(path: str, body: dict, spool: bool = True) -> dict | None:
    return None


def branch_id_for_label(label: str) -> str:
    return ""


def proposal(branch: str, date: str, time: str) -> dict | None:
    return None


async def load_confirmed(phone: str) -> dict | None:
    return None


async def push_outbound_started(call) -> None:
    return None


async def push_outbound_after(call, result: str) -> None:
    return None
