"""Check the editorial limit on a JSON array of finished posts, including numbering."""
import json
import sys


def lengths(posts):
    if not isinstance(posts, list) or not posts:
        raise ValueError("Supply a JSON array with at least one post")
    for i, post in enumerate(posts, 1):
        if not isinstance(post, str) or not post.strip() or len(post) >= 280:
            raise ValueError(f"Post {i} must contain 1 to 279 characters")
    return list(map(len, posts))


if __name__ == "__main__":
    try:
        print(json.dumps(lengths(json.load(sys.stdin))))
    except ValueError as error:
        sys.exit(str(error))
