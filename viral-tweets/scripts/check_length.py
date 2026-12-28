"""Check length and deterministic style rules on a JSON array of finished posts."""

import argparse
import json
import re
import sys

STANDARD_MAX_CHARS = 279
EXTENDED_MAX_CHARS = 25000

URL_RE = re.compile(r"https?://\S+")
HASHTAG_RE = re.compile(r"(?:^|(?<=\s))#[A-Za-z0-9_]*[A-Za-z][A-Za-z0-9_]*")
THREAD_PREFIX_RE = re.compile(r"^\s*(\d+)/(?:(\d+))?(?:\s+|$)")
WEAK_OPENER_RE = re.compile(
    r"^(?:i\s+want\s+to\s+share\s+(?:my\s+)?thoughts\s+on|thread\s+about|some\s+thoughts\s+on)\b",
    re.IGNORECASE,
)
EMOJI_BULLET_RE = re.compile(
    r"^(?:[0-9#*]\ufe0f?\u20e3|[\U0001F300-\U0001FAFF\u2600-\u27BF\u23E9-\u23FA\u2B05-\u2B55])"
)


def _check_post(post: str, index: int, total: int, max_chars: int) -> None:
    if not isinstance(post, str) or not post.strip() or len(post) > max_chars:
        raise ValueError(f"Post {index} must contain 1 to {max_chars} characters")

    body = post.lstrip()
    if total > 1:
        match = THREAD_PREFIX_RE.match(body)
        if not match or int(match.group(1)) != index or (match.group(2) and int(match.group(2)) != total):
            raise ValueError(f"Post {index} must start with thread numbering '{index}/' or '{index}/{total}'")
        body = body[match.end():]
    else:
        match = THREAD_PREFIX_RE.match(body)
        if match:
            body = body[match.end():]

    text_no_urls = URL_RE.sub("", body)

    if ";" in text_no_urls:
        raise ValueError(f"Post {index} contains a semicolon; use short sentences instead")

    hashtags = HASHTAG_RE.findall(text_no_urls)
    if len(hashtags) > 2:
        raise ValueError(f"Post {index} has {len(hashtags)} hashtags (maximum 2)")

    if WEAK_OPENER_RE.match(body):
        raise ValueError(f"Post {index} starts with a weak opener")

    emoji_bullet_lines = sum(
        1 for line in (ln.strip() for ln in body.splitlines()) if line and EMOJI_BULLET_RE.match(line)
    )
    if emoji_bullet_lines >= 2:
        raise ValueError(f"Post {index} uses emojis as structural list bullets")


def lengths(posts, *, extended: bool = False):
    if not isinstance(posts, list) or not posts:
        raise ValueError("Supply a JSON array with at least one post")
    if extended and len(posts) > 1:
        raise ValueError("Extended mode validates a single post")
    max_chars = EXTENDED_MAX_CHARS if extended else STANDARD_MAX_CHARS
    total = len(posts)
    for i, post in enumerate(posts, 1):
        _check_post(post, i, total, max_chars)
    return list(map(len, posts))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--extended",
        action="store_true",
        help=f"Validate a single extended post up to {EXTENDED_MAX_CHARS} characters",
    )
    args = parser.parse_args(argv)
    try:
        print(json.dumps(lengths(json.load(sys.stdin), extended=args.extended)))
    except ValueError as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
