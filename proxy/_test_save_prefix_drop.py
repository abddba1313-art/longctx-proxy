"""Repro for the 21:56 / 22:05 transform crash.

The "只丢不摘" path deletes whole messages, so `messages` ends up shorter than
`orig_keys`. `_save_prefix` bounded its indices only against `orig_keys`, so a
recorded transform index pointing at a dropped message indexed past the end of
`messages` -> IndexError -> "transform failed" -> the request fell through and
the engine answered 404.

Run:  python _test_save_prefix_drop.py
"""
import os
import sys

sys.argv = [sys.argv[0]]  # keep proxy.py's module-level arg parsing quiet
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import proxy  # noqa: E402


def msg(text):
    return {"role": "user", "content": text}


def main():
    n_orig = 160
    messages = [msg("m%d" % i) for i in range(n_orig)]
    orig_keys = proxy._message_keys(messages)

    # Pretend the drop loop removed the oldest 120 messages, keeping the tail.
    dropped = 120
    survivors = messages[dropped:]

    # Transforms recorded *before* the drops: indices are pre-drop positions.
    log_map = {5: "digest", 40: "digest", 119: "digest", 155: "digest"}

    conv = "test-conv-save-prefix-drop"
    try:
        proxy._save_prefix(conv, survivors, orig_keys, {}, set(), log_map)
    except IndexError as exc:
        print("[FAIL] IndexError: %s" % exc)
        return 1

    saved = proxy._prefix_mem[conv]
    kinds = {k: v["kind"] for k, v in saved["xform"].items()}
    print("[OK] no IndexError; %d/%d recorded transforms survived the drop"
          % (len(kinds), len(log_map)))
    print("     keys kept:", len(saved["keys"]))
    for i in sorted(log_map):
        in_range = i - dropped >= 0 and i - dropped < len(survivors)
        print("     idx %3d -> %s" % (i, "kept" if in_range else "skipped (dropped)"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
