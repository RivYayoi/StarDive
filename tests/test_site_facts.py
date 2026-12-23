"""Keep StarDive's bilingual source documentation distinct from upstream releases."""

import re
import tomllib
from pathlib import Path

from freefall.config import RAIXIS_SEED

ROOT = Path(__file__).resolve().parents[1]


def read(path):
    return (ROOT / path).read_text(encoding="utf-8")


def test_current_desktop_and_preview_platforms_are_distinguished():
    platforms = read("docs/base/README.md")
    for name in ["macOS", "Windows", "Linux"]:
        assert name in platforms
    assert "Windows x64 预览" in platforms and "Linux x86_64 预览" in platforms
    assert "仅源码" in platforms and "未附新版安装包" in platforms
    assert "macOS, Windows and Linux" in read("docs/llms.txt")


def test_windows_desktop_and_cli_have_distinct_documentation_links():
    for name in ("README.md", "README.en.md", "docs/README.md", "docs/llms.txt"):
        page = read(name)
        assert "clients/windows-app/README.md" in page, name
        assert "clients/windows/README.md" in page, name
    for name in ("README.md", "README.en.md"):
        intro = read(name).split("## ", 1)[0]
        assert "macOS" in intro and "Windows" in intro, name


def test_bilingual_guides_identify_the_source_product_and_document_the_profile():
    version = tomllib.loads(read("pyproject.toml"))["project"]["version"]
    for name in ("README.md", "README.en.md", "DOUBAO.zh-CN.md", "docs/llms.txt"):
        page = read(name)
        assert "StarDive" in page and version in page, name
        assert "starixs/StarDive" in page, name
        if name == "README.md":
            assert "锐识账号" in page, name
        elif name == "README.en.md":
            assert "Raixis" in page, name
        else:
            assert "coze-2-2-turbo-261215" in page, name


def test_setup_and_public_index_use_the_official_account_profile():
    guide = read("DOUBAO.zh-CN.md")
    index = read("docs/llms.txt")
    assert "锐识账号" in guide and ".venv/bin/stardive login" in guide
    assert "Raixis account" in index
    assert RAIXIS_SEED in guide and RAIXIS_SEED in index
    assert "ark.volcengine.com/region:cn-beijing/apiKey" not in guide
    assert "使用离线演示模型" not in guide and "synthetic local example" not in index


def test_published_source_links_resolve():
    for file in (
        "README.md",
        "README.en.md",
        "DOUBAO.zh-CN.md",
        "MCP-CLIENTS.md",
        "clients/README.md",
        "clients/windows/README.md",
        "clients/windows-app/README.md",
        "windows-ui/README.md",
        "docs/base/README.md",
        "docs/README.md",
        "docs/design/implementation.md",
    ):
        for target in re.findall(r"\]\(([^ )]+)\)", read(file)):
            path = target.split("#", 1)[0]
            if path and "://" not in path and not path.startswith("mailto:"):
                assert (ROOT / file).parent.joinpath(path).exists(), (file, target)


def test_pinned_baseline_and_original_license_remain_visible():
    text = read("docs/base/upstream.md")
    assert "https://github.com/walidboulanouar/freefall/releases/tag/v0.3.0" in text
    assert "67d375713405aab12cea4bc5eadab121d822af71" in text
    assert "Freefall-MIT.txt" in text and "NOTICE.md" in text
    for number in (396, 852, 988, 1056, 1941):
        assert f"/pull/{number})" in text
