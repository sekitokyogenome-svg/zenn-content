"""Zenn 保存失敗の原因（title 70文字超・slug 50文字超・topics 5個超）を自動で直す。

ガード（zenn_title_guard.py）は検出だけなので、直すまでデプロイ全体が止まる。
こちらは push のたびに先に走り、直せるものは直してコミットし返す。
直し方は保守的に:
  - title: 70文字以内の最後の区切り（— / ： / 、）で切る。区切りが無ければ70文字で切る
  - slug : ハイフン境界で50文字以内に切る（衝突したら末尾に -2, -3…）
  - topics: 先頭5個まで
本文・published・publish_queue には触らない。
"""
import glob
import os
import re
import sys

TITLE_MAX = 70
SLUG_MAX = 50
TOPICS_MAX = 5


def utf16_len(s):
    return len(s.encode("utf-16-le")) // 2


def truncate_utf16(s, limit):
    out = ""
    for ch in s:
        if utf16_len(out + ch) > limit:
            break
        out += ch
    return out


def shorten_title(title):
    if utf16_len(title) <= TITLE_MAX:
        return title
    head = truncate_utf16(title, TITLE_MAX)
    # 区切りで切れるなら、文の途中で切るよりそちらを優先（短すぎる場合は除く）
    best = -1
    for sep in (" — ", "：", "、", " - "):
        idx = head.rfind(sep)
        if idx > best and utf16_len(head[:idx]) >= 40:
            best = idx
    if best > 0:
        return head[:best].rstrip(" 、：-—")
    # 英単語の途中で切らないよう、空白境界が近ければそこで切る
    sp = head.rfind(" ")
    if sp > 0 and utf16_len(head[:sp]) >= 50:
        return head[:sp].rstrip(" 、：-—・のとにをへ")
    return head.rstrip(" 、：-—・")


def shorten_slug(slug, taken):
    if len(slug) <= SLUG_MAX and re.match(r"^[a-z0-9_-]+$", slug):
        return slug
    s = re.sub(r"[^a-z0-9_-]", "-", slug.lower())
    s = s[:SLUG_MAX]
    if "-" in s:
        cut = s.rfind("-")
        if cut >= 12:
            s = s[:cut]
    s = s.strip("-_") or "article"
    base, n = s, 2
    while s in taken:
        suffix = f"-{n}"
        s = base[: SLUG_MAX - len(suffix)].rstrip("-_") + suffix
        n += 1
    return s


def main():
    apply = "--apply" in sys.argv
    files = sorted(glob.glob("articles/*.md"))
    taken = {os.path.splitext(os.path.basename(f))[0] for f in files}
    changes = []
    for f in files:
        text = open(f, encoding="utf-8").read()
        m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
        if not m:
            continue
        head, new_head = m.group(1), m.group(1)

        tm = re.search(r'^title:\s*(.*)$', new_head, re.M)
        if tm:
            raw = tm.group(1).strip()
            quoted = raw[:1] in "\"'" and raw[-1:] == raw[:1]
            title = raw[1:-1] if quoted else raw
            fixed = shorten_title(title)
            if fixed != title:
                changes.append(f"{f}: title {utf16_len(title)}->{utf16_len(fixed)}文字 「{title}」->「{fixed}」")
                new_head = new_head[: tm.start(1)] + f'"{fixed}"' + new_head[tm.end(1):]

        top = re.search(r'^topics:\s*\[(.*)\]', new_head, re.M)
        if top:
            items = [x.strip() for x in top.group(1).split(",") if x.strip()]
            if len(items) > TOPICS_MAX:
                changes.append(f"{f}: topics {len(items)}->{TOPICS_MAX}個")
                new_head = new_head[: top.start(1)] + ", ".join(items[:TOPICS_MAX]) + new_head[top.end(1):]

        if new_head != head:
            text = text[: m.start(1)] + new_head + text[m.end(1):]
            if apply:
                open(f, "w", encoding="utf-8").write(text)

        slug = os.path.splitext(os.path.basename(f))[0]
        fixed_slug = shorten_slug(slug, taken - {slug})
        if fixed_slug != slug:
            changes.append(f"{f}: slug {len(slug)}->{len(fixed_slug)}文字 {slug} -> {fixed_slug}")
            taken.discard(slug)
            taken.add(fixed_slug)
            if apply:
                os.rename(f, os.path.join(os.path.dirname(f), fixed_slug + ".md"))

    for c in changes:
        print(c)
    print(f"{len(changes)} 件{'修正' if apply else '（dry-run）'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
