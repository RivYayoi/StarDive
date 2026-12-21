"""Opt-in one provider request per invocation. No screen or chat is read."""

import asyncio
import io
import os
from pathlib import Path
import re
import sys

from PIL import Image, ImageDraw


async def probe(provider):
    stage = Path(sys.executable).parents[2]
    sys.path.insert(0, str(stage))
    os.chdir(stage)
    for key in list(os.environ):
        if key.startswith(("STARDIVE_", "FREEFALL_", "RAIXIS_", "SEEDDIVE_")) or key.endswith(
            ("_BASE_URL", "_API_KEY")
        ):
            del os.environ[key]
    home = str(Path(os.environ["LOCALAPPDATA"]) / "StarDiveIslandTest007" / "Service")
    os.environ.update(HOME=home, USERPROFILE=home, STARDIVE_DESKTOP_UI="1", FREEFALL_EXIT_WITH_APP="1")
    import bridge
    from freefall.providers import get_provider
    from freefall.types import Frame, Message

    _, spec, env = bridge.DIRECT[provider]
    key = bridge.saved_key(provider)
    if not key:
        print(provider, "no saved key")
        return
    os.environ[env] = bridge.check_key_format(key)
    try:
        model = get_provider(spec)
    finally:
        del os.environ[env]
    if (
        model.base_url
        != {"ark": "https://ark.cn-beijing.volces.com/api/v3", "deepseek": "https://api.deepseek.com"}[provider]
    ):
        raise RuntimeError("unexpected destination")
    image = Image.new("RGB", (1000, 600), "#253043")
    draw = ImageDraw.Draw(image)
    draw.rectangle((116, 395, 286, 455), fill="#ed4030")
    draw.rectangle((715, 103, 885, 163), fill="#2060ed")
    buf = io.BytesIO()
    image.save(buf, "JPEG")
    message = Message(
        "user", "按红、蓝的顺序找出两个矩形中心。坐标分别归一化到0至1000，左上角是原点。只回复4个整数 x1 y1 x2 y2。"
    )
    try:
        async with asyncio.timeout(35):
            reply = "".join(
                [
                    chunk
                    async for chunk in model.stream(
                        [message], images=[Frame(buf.getvalue(), 1000, 600, 0)], max_tokens=256
                    )
                ]
            )
        nums = re.findall(r"\b\d{1,4}\b", reply)
        ok = len(nums) == 4 and all(
            a <= int(n) <= b for n, (a, b) in zip(nums, [(116, 286), (659, 758), (715, 885), (172, 271)])
        )
        print(spec, "reply_chars", len(reply), "both_centers_inside", ok)
    except Exception as exc:
        status = getattr(exc, "status", None)
        print(spec, type(exc).__name__, status if isinstance(status, int) else "-", bridge.problem(str(exc), provider))


if __name__ == "__main__":
    if sys.argv[1:] not in (["--live", "ark"], ["--live", "deepseek"]):
        raise SystemExit("Requires explicit approval for one paid synthetic vision call per provider.")
    asyncio.run(probe(sys.argv[2]))
