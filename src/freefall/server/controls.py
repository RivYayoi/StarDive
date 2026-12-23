"""Single-task visible controls. Never promote a hint to an actionable table."""

import re
import uuid

from ..elements import parse_table


def read_controls(reply, frame):
    if not isinstance(reply, dict) or reply.get("frame") != [frame.width, frame.height]:
        return None
    token = reply.get("controls_table")
    if not isinstance(token, str) or not re.fullmatch(r"ui_[a-zA-Z0-9-]{1,60}", token):
        return None
    try:
        table = parse_table(dict(reply, table=token, frame_seq=frame.seq))
    except (ValueError, TypeError, AttributeError):
        return None
    if not table or table.truncated or len(table) != len(reply["elements"]):
        return None
    ids = {e.get("id") for e in table.elements.values()}
    return table if None not in ids and len(ids) == len(table) else None


async def visible_controls(s, frame):
    key = "ui_" + uuid.uuid4().hex
    reply = await s.request(key, "ax.query", 0.35, query_id=key, controls_frame=frame.seq)
    return read_controls(reply, frame)
