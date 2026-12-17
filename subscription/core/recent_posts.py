"""离线核对 X 帖子分页。只读本地清单，不联网，不保存原文。

python core/recent_posts.py --author Demo --before 2026-01-01T00:00:00Z
再次调用时保持这两个参数，追加 --pages pages.json。UTF-8 文件为从新到旧
依次取得的所有页，每页为一个数组。示例数据仅用于演示格式。
[[{"id":"1874244142494646279","author":"Demo","created_at":"2025-01-01T00:00:00Z",
   "public":true,"repost":false,"full_text":false}]]

使用不带 @ 的账号名、十进制字符串 ID、UTC 时间（秒或毫秒）和布尔值。
repost 仅指纯转发。节选或无法确认全文时填 full_text=false，保留在原位，
计入 excerpt_ids。missing 仅表示尚缺的条数。next 为下一页条件（max_id 含
边界），遇空页或收满 30 条即为 null。需另核来源、连续性和实际阅读证据。
"""

import argparse
import json
import re
from datetime import datetime, timedelta, timezone

TARGET, LIMIT = 30, 10
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(milliseconds=1288834974657)
FIELDS = {"id", "author", "created_at", "public", "repost", "full_text"}


class Invalid(Exception):
    pass


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Invalid("INVALID_ARGUMENTS")


def unique_fields(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise Invalid("DUPLICATE_FIELD")
    return data


def instant(value):
    pattern = r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{3})?Z"
    if not isinstance(value, str) or not re.fullmatch(pattern, value, re.ASCII):
        raise Invalid("INVALID_TIME")
    try:
        return datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError:
        raise Invalid("INVALID_TIME") from None


def plan(author, before, pages):
    if not isinstance(author, str) or not re.fullmatch(r"[A-Za-z0-9_]{1,15}", author):
        raise Invalid("INVALID_AUTHOR")
    cutoff = instant(before)
    if not isinstance(pages, list):
        raise Invalid("INVALID_PAGES")
    count, last, stopped, excerpts = 0, None, False, []
    for page in pages:
        if stopped or count == TARGET:
            raise Invalid("AFTER_STOP")
        if not isinstance(page, list) or len(page) > min(LIMIT, TARGET - count):
            raise Invalid("INVALID_PAGE")
        stopped = not page
        for item in page:
            if not isinstance(item, dict) or item.keys() != FIELDS:
                raise Invalid("INVALID_FIELDS")
            name = item["author"]
            if not isinstance(name, str) or not name.isascii() or name.lower() != author.lower():
                raise Invalid("AUTHOR_MISMATCH")
            if item["public"] is not True or item["repost"] is not False:
                raise Invalid("INELIGIBLE_POST")
            if not isinstance(item["full_text"], bool):
                raise Invalid("INVALID_FULL_TEXT")
            raw = item["id"]
            if not isinstance(raw, str) or not re.fullmatch(r"[1-9][0-9]{0,18}", raw) or int(raw) >= 2**63:
                raise Invalid("INVALID_ID")
            post_id = int(raw)
            if last is not None and post_id >= last:
                raise Invalid("DUPLICATE_OR_OUT_OF_ORDER")
            posted = EPOCH + timedelta(milliseconds=post_id >> 22)
            reported = instant(item["created_at"])
            if posted >= cutoff or reported != (posted if "." in item["created_at"] else posted.replace(microsecond=0)):
                raise Invalid("TIME_MISMATCH_OR_AFTER_CUTOFF")
            if not item["full_text"]:
                excerpts.append(raw)
            last, count = post_id, count + 1
    query = None
    if not stopped and count < TARGET:
        query = {"author": author, "before": before, "limit": min(LIMIT, TARGET - count)}
        if last is not None:
            query["max_id"] = str(last - 1)
    return {"received": count, "missing": TARGET - count, "excerpt_ids": excerpts,
            "next": query, "latest_verified": False, "reading_verified": False}


def main(argv=None):
    parser = Parser(prog="recent_posts.py", allow_abbrev=False)
    parser.add_argument("--author", required=True)
    parser.add_argument("--before", required=True)
    parser.add_argument("--pages")
    try:
        args = parser.parse_args(argv)
        pages = []
        if args.pages is not None:
            with open(args.pages, encoding="utf-8-sig") as stream:
                pages = json.load(stream, object_pairs_hook=unique_fields)
        result = plan(args.author, args.before, pages)
    except Invalid as error:
        result = {"error": str(error)}
    except (OSError, ValueError, RecursionError, OverflowError):
        result = {"error": "INVALID_FILE"}
    print(json.dumps(result))
    return 2 if "error" in result else 0


if __name__ == "__main__":
    raise SystemExit(main())
