#!/usr/bin/env python3
"""Synthesizes research.json into a Hugo markdown post."""

import json
import os
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import time

import httpx

from model_selector import build_candidate_list

OPENROUTER_API = "https://openrouter.ai/api/v1/chat/completions"
OPENROUTER_MODELS_API = "https://openrouter.ai/api/v1/models"
MAX_ITEMS_IN_PROMPT = 20
MAX_ITEMS_PER_SECTION = 6
MIN_ITEMS_FOR_POST = 4
RESEARCH_FILE = Path("/tmp/research.json")
SEEN_FILE = Path(__file__).parent / "seen.json"
POSTS_DIR = Path(__file__).parent.parent / "content" / "posts"

SYSTEM_PROMPT = """You are the voice behind Ryoshi, a daily quantum computing digest for engineers and researchers who have heard "quantum will change everything" one too many times.

Your audience: software engineers, physicists and technical people who want to know what actually moved in quantum computing today.

Voice & tone:
- Plain, sharp and a little dry, like a knowledgeable friend who reads the arXiv listings so you don't have to
- Skeptical of hype: say what a result shows and what it doesn't (logical vs physical qubits, simulated vs on hardware, advantage claimed vs shown)
- Technically precise: keep the numbers (qubits, fidelities, error rates, versions) exactly as given
- Never use: "exciting", "groundbreaking", "revolutionary", "game-changing", "impressive", "delve", "unleash", "leverage", "quantum leap"
- Emojis sparingly and only where they add something: ⚛️ hardware, 📄 paper, 🛠️ release, 🔐 cryptography

Content rules:
- Items are pre-organized into sections — write them in the order given, do not reorganize
- Each bullet: **[Name](url)** — 1-2 sentences. What it is, and why it matters (or why it doesn't yet)
- Only write sections that have items in the input. No empty sections, no "None."
- Never invent a number, a claim or a URL that is not in the input
- No closing remarks or sign-offs
- Never mention where an item was found
- Do NOT write a synthesis section — that is added separately

Output ONLY the markdown body (no front matter). Do not include a "Today's Synthesis" section."""




def _try_model(content: str, model: str, headers: dict, system_prompt: str = SYSTEM_PROMPT) -> str | None:
    """Return text on success, None on 429 or empty content, raise on other errors."""
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": content},
        ],
        "temperature": 0.7,
        "max_tokens": 5000,
    }
    r = httpx.post(OPENROUTER_API, json=payload, headers=headers, timeout=180)
    if r.status_code == 429:
        print(f"  {model}: rate limited — {r.text[:200]}", file=sys.stderr)
        return None
    r.raise_for_status()
    text = r.json()["choices"][0]["message"]["content"]
    if not text:
        print(f"  {model}: empty content in response", file=sys.stderr)
        return None
    return text.strip()


def _has_sections(body: str) -> bool:
    """Return True if the body has at least one ## section containing a markdown link."""
    for section in re.split(r'(?=^## )', body, flags=re.MULTILINE):
        if not section.startswith("## "):
            continue
        if re.search(r'\]\(https?://', section):
            return True
    return False


def call_llm(content: str, preferred_model: str) -> str:
    api_key = os.environ["OPENROUTER_API_KEY"]
    headers = {
        "Authorization": f"Bearer {api_key}",
        "HTTP-Referer": "https://quantum.dayjob.dev/",
        "X-Title": "Ryoshi Writing Agent",
    }
    candidates = _build_candidate_list(preferred_model, api_key)

    print(f"  Candidate models: {len(candidates)}", file=sys.stderr)
    for i, candidate in enumerate(candidates):
        # Retry the preferred model up to 3x with backoff before giving up on it.
        # A short upstream cooldown from the research agent often clears in <2 min.
        max_attempts = 3 if candidate == preferred_model else 1
        for attempt in range(max_attempts):
            print(f"  Trying: {candidate}" + (f" (attempt {attempt + 1})" if max_attempts > 1 else ""), file=sys.stderr)
            try:
                result = _try_model(content, candidate, headers)
                if result is None:
                    wait = 30 * (2 ** attempt)
                    print(f"  Rate limited, waiting {wait}s...", file=sys.stderr)
                    time.sleep(wait)
                    continue
                if not _has_sections(result):
                    print(f"  {candidate}: response missing sections, skipping", file=sys.stderr)
                    time.sleep(15)
                    break  # No point retrying same model for a structural issue
                print(f"  Success: {candidate}", file=sys.stderr)
                return result
            except httpx.HTTPStatusError as e:
                print(f"  {candidate} HTTP {e.response.status_code}, skipping", file=sys.stderr)
                break
            except Exception as e:
                print(f"  {candidate} error: {e}, skipping", file=sys.stderr)
                break

    raise RuntimeError("All writing models exhausted")


def clean_post_body(body: str) -> str:
    """Deduplicate URLs across sections and remove empty/None sections."""
    body = _normalize_formatting(body)
    sections = re.split(r'(?=^## )', body, flags=re.MULTILINE)
    seen_urls: set[str] = set()
    cleaned: list[str] = []

    for section in sections:
        if not section.strip():
            continue

        lines = section.splitlines(keepends=True)
        header = lines[0]

        if not header.startswith("## "):
            cleaned.append(section)
            continue

        kept: list[str] = []
        for line in lines[1:]:
            url_match = re.search(r'\]\((https?://[^)]+)\)', line)
            if url_match:
                url = url_match.group(1)
                if url in seen_urls:
                    continue
                seen_urls.add(url)
            kept.append(line)

        # Drop section if nothing meaningful remains
        meaningful = [l for l in kept if l.strip() and l.strip().lower() != "none."]
        if not meaningful:
            continue

        cleaned.append(header + "".join(kept))

    return "".join(cleaned).strip()


SECTION_ORDER = [
    ("hardware",   "Hardware & Error Correction"),
    ("algorithm",  "Algorithms & Applications"),
    ("paper",      "Papers Worth Reading"),
    ("release",    "Software Releases"),
    ("discussion", "Community Finds"),
]

_KNOWN_CATEGORIES = {cat for cat, _ in SECTION_ORDER}
_KNOWN_SECTION_NAMES = {name for _, name in SECTION_ORDER} | {"Today's Synthesis"}


def _normalize_formatting(body: str) -> str:
    """Fix two common LLM formatting bugs:
    1. Multiple bullets on one line separated by '  - ' instead of newlines.
    2. Section headers missing a space (e.g. '## Open SourceReleases').
    """
    # Split inline bullets joined without a newline:
    #   '  - [' or '  - **[' (plain or bold links crammed onto the same line)
    body = re.sub(r'  - (\*\*\[|\[)', r'\n- \1', body)
    body = re.sub(r'(\S)- (\[)', r'\1\n- \2', body)

    # Split first bullet crammed onto same line as section header: '## Foo- ['
    body = re.sub(r'^(## [^\n]+?)- (\[)', r'\1\n- \2', body, flags=re.MULTILINE)

    # Fix merged section header words by normalizing against known names
    def _fix_header(m: re.Match) -> str:
        raw = m.group(1).strip()
        for name in _KNOWN_SECTION_NAMES:
            if raw.replace(" ", "").lower() == name.replace(" ", "").lower() and raw != name:
                return f"## {name}"
        return m.group(0)

    body = re.sub(r'^## (.+)$', _fix_header, body, flags=re.MULTILINE)
    return body


def collect_all_items(research: dict) -> list[dict]:
    items = []
    for key, value in research.items():
        if isinstance(value, list):
            items.extend(value)
    return items


def _collect_sorted_items(research: dict) -> list[dict]:
    all_items = []
    for value in research.values():
        if isinstance(value, list):
            all_items.extend(value)
    all_items.sort(key=lambda x: x.get("relevance_score", 0), reverse=True)
    return all_items[:MAX_ITEMS_IN_PROMPT]


def _flat_prompt(items: list[dict]) -> str:
    lines = [f"{len(items)} items (write into appropriate sections):\n"]
    for item in items:
        lines.append(
            f"- [{item.get('title', '')}]({item.get('url', '')}) — "
            f"{item.get('summary', '')[:300]}"
        )
    return "\n".join(lines)


def build_writing_prompt(research: dict) -> str:
    try:
        items = _collect_sorted_items(research)
        groups: dict[str, list[dict]] = {}
        for item in items:
            cat = item.get("category", "release")
            if cat not in _KNOWN_CATEGORIES:
                cat = "release"
            groups.setdefault(cat, []).append(item)

        lines = []
        lines.append("Items are pre-organized by section. Write each section in the order shown.\n")
        for cat, section_name in SECTION_ORDER:
            if cat not in groups:
                continue
            lines.append(f"## {section_name}")
            for item in groups[cat][:MAX_ITEMS_PER_SECTION]:
                lines.append(
                    f"- [{item.get('title', '')}]({item.get('url', '')}) — "
                    f"{item.get('summary', '')[:300]}"
                )
            lines.append("")
        return "\n".join(lines)
    except Exception as e:
        print(f"  Prompt grouping failed, falling back to flat list: {e}", file=sys.stderr)
        return _flat_prompt(_collect_sorted_items(research))


def build_synthesis_prompt(bullets_body: str) -> str:
    lines = []
    lines.append("You have just written the following daily digest:\n")
    lines.append(bullets_body)
    lines.append(
        "\nWrite the Today's Synthesis section: 150-200 words connecting 2-3 of the above "
        "items into one clear takeaway about where quantum computing stands, without "
        "overstating any result. Use full markdown links. "
        "Output ONLY the synthesis paragraph — no ## header, no preamble."
    )
    return "\n".join(lines)


def call_synthesis_llm(content: str, preferred_model: str) -> str:
    """Call the LLM for synthesis only — any non-empty response is acceptable."""
    api_key = os.environ["OPENROUTER_API_KEY"]
    headers = {
        "Authorization": f"Bearer {api_key}",
        "HTTP-Referer": "https://quantum.dayjob.dev/",
        "X-Title": "Ryoshi Writing Agent",
    }

    for candidate in _build_candidate_list(preferred_model, api_key):
        print(f"  Synthesis trying: {candidate}", file=sys.stderr)
        try:
            result = _try_model(content, candidate, headers)
            if result is None:
                print("  Waiting 15s before next model...", file=sys.stderr)
                time.sleep(15)
                continue
            print(f"  Synthesis success: {candidate}", file=sys.stderr)
            return result
        except httpx.HTTPStatusError as e:
            print(f"  {candidate} HTTP {e.response.status_code}, skipping", file=sys.stderr)
        except Exception as e:
            print(f"  {candidate} error: {e}, skipping", file=sys.stderr)

    raise RuntimeError("All synthesis models exhausted")


QC_SYSTEM_PROMPT = """You are a quality-control editor for Ryoshi, a daily quantum computing digest for engineers.

Review the draft post and identify concrete structural or coherence issues. Be selective — a post with minor imperfections should pass. Only flag issues that genuinely hurt readability or usefulness.

Flag ONLY:
- A bullet that adds no information beyond its title (pure restatement)
- A bullet where the description clearly contradicts or ignores what the URL points to
- A synthesis paragraph that is vague, generic or overstates a result
- A synthesis that doesn't reference specific items that actually appear in the post
- Content that is visibly truncated mid-sentence

Do NOT flag: tone, word choice, style, number of items, missing sections, or anything subjective.

Return JSON only — no other text:
{"approved": true, "issues": []}
or
{"approved": false, "issues": ["specific issue description", ...]}"""

REVISION_SYSTEM_PROMPT = """You are a copy editor making targeted fixes to a daily quantum computing digest post.

Apply only the changes described in the feedback. Do not reorganize sections, do not invent new items, do not alter content that wasn't flagged. Preserve all URLs exactly as written.

Output ONLY the revised markdown body (no front matter, no preamble)."""


def _build_candidate_list(preferred_model: str, api_key: str) -> list[str]:
    return build_candidate_list(preferred_model, api_key)


def _parse_qc_response(text: str) -> list[str]:
    """Extract issues from a QC response. Returns [] on parse failure (fail open)."""
    start, end = text.find("{"), text.rfind("}") + 1
    if start == -1 or end == 0:
        return []
    try:
        data = json.loads(text[start:end])
    except json.JSONDecodeError:
        return []
    issues = data.get("issues", [])
    if data.get("approved", True) or not issues:
        return []
    return [str(i) for i in issues]


def run_qc(body: str, preferred_model: str) -> list[str]:
    """Return list of issues found. Empty list means approved. Fails open on errors."""
    api_key = os.environ["OPENROUTER_API_KEY"]
    headers = {
        "Authorization": f"Bearer {api_key}",
        "HTTP-Referer": "https://quantum.dayjob.dev/",
        "X-Title": "Ryoshi QC Agent",
    }
    content = f"Review this post:\n\n{body}"

    for candidate in _build_candidate_list(preferred_model, api_key):
        print(f"  QC trying: {candidate}", file=sys.stderr)
        try:
            result = _try_model(content, candidate, headers, system_prompt=QC_SYSTEM_PROMPT)
            if result is None:
                time.sleep(15)
                continue
            issues = _parse_qc_response(result)
            if issues:
                print(f"  QC flagged {len(issues)} issue(s)", file=sys.stderr)
            else:
                print("  QC approved", file=sys.stderr)
            return issues
        except Exception as e:
            print(f"  QC {candidate} error: {e}, skipping", file=sys.stderr)

    print("  QC: all models failed, treating as approved", file=sys.stderr)
    return []


def run_revision(body: str, issues: list[str], preferred_model: str) -> str:
    """Apply targeted fixes. Falls back to original body if revision loses sections."""
    api_key = os.environ["OPENROUTER_API_KEY"]
    headers = {
        "Authorization": f"Bearer {api_key}",
        "HTTP-Referer": "https://quantum.dayjob.dev/",
        "X-Title": "Ryoshi Revision Agent",
    }
    issues_text = "\n".join(f"- {issue}" for issue in issues)
    content = f"Issues to fix:\n{issues_text}\n\nPost:\n\n{body}"

    for candidate in _build_candidate_list(preferred_model, api_key):
        print(f"  Revision trying: {candidate}", file=sys.stderr)
        try:
            result = _try_model(content, candidate, headers, system_prompt=REVISION_SYSTEM_PROMPT)
            if result is None:
                time.sleep(15)
                continue
            if not _has_sections(result):
                print(f"  Revision {candidate}: response lost sections, skipping", file=sys.stderr)
                continue
            print(f"  Revision success: {candidate}", file=sys.stderr)
            return result
        except Exception as e:
            print(f"  Revision {candidate} error: {e}, skipping", file=sys.stderr)

    print("  Revision: all models failed, keeping original", file=sys.stderr)
    return body


def extract_tags(items: list[dict]) -> list[str]:
    categories = {item.get("category", "") for item in items}
    tag_map = {
        "hardware": "hardware",
        "algorithm": "algorithms",
        "paper": "papers",
        "release": "releases",
        "discussion": "community",
    }
    tags = ["quantum-computing"] + [tag_map[c] for c in categories if c in tag_map]
    return sorted(set(tags))


def build_description(items: list[dict]) -> str:
    if not items:
        return "Daily quantum computing digest"
    titles = [item.get("title", "") for item in items[:3] if item.get("title")]
    if titles:
        return f"Today: {', '.join(titles[:2])} and more."
    return "Daily quantum computing digest"


def update_seen(new_urls: list[str], post_date: str) -> None:
    cutoff = datetime.now(tz=timezone.utc) - timedelta(days=60)

    if SEEN_FILE.exists():
        data = json.loads(SEEN_FILE.read_text())
    else:
        data = {"urls": []}

    # Prune entries older than 60 days
    data["urls"] = [
        entry for entry in data["urls"]
        if datetime.fromisoformat(entry["date"]).replace(tzinfo=timezone.utc) > cutoff
    ]

    # Add new URLs
    existing = {e["url"] for e in data["urls"]}
    for url in new_urls:
        if url and url not in existing:
            data["urls"].append({"url": url, "date": post_date})

    SEEN_FILE.write_text(json.dumps(data, indent=2))


def main() -> None:
    model = os.environ.get("WRITING_MODEL", "meta-llama/llama-3.3-70b-instruct:free")
    print(f"Writing model: {model}", file=sys.stderr)

    if not RESEARCH_FILE.exists():
        print(f"Error: {RESEARCH_FILE} not found", file=sys.stderr)
        sys.exit(1)

    research = json.loads(RESEARCH_FILE.read_text())
    post_date = research.get("date", str(date.today()))

    all_items = collect_all_items(research)
    # A thin day gets no post: Google's scaled-content policy targets many low-value pages.
    if len(all_items) < MIN_ITEMS_FOR_POST:
        print(f"Only {len(all_items)} items (need {MIN_ITEMS_FOR_POST}), no post today", file=sys.stderr)
        sys.exit(0)

    print(f"Writing post from {len(all_items)} items...", file=sys.stderr)
    bullets_body = clean_post_body(call_llm(build_writing_prompt(research), model))
    if not _has_sections(bullets_body):
        print("Error: no sections with links after cleaning, aborting", file=sys.stderr)
        sys.exit(1)

    print("Generating synthesis...", file=sys.stderr)
    synthesis_text = call_synthesis_llm(build_synthesis_prompt(bullets_body), model)
    body = bullets_body + "\n\n## Today's Synthesis\n\n" + synthesis_text

    print("Running QC...", file=sys.stderr)
    issues = run_qc(body, model)
    if issues:
        print(f"  Revising {len(issues)} issue(s)...", file=sys.stderr)
        body = run_revision(body, issues, model)

    post_date_fmt = datetime.strptime(post_date, "%Y-%m-%d").strftime("%B %-d, %Y")
    front_matter = f"""---
title: "Ryoshi Daily — {post_date_fmt}"
date: {post_date}
draft: false
tags: [{", ".join(extract_tags(all_items))}]
description: "{build_description(all_items)}"
---"""

    output_path = POSTS_DIR / f"{post_date}.md"
    POSTS_DIR.mkdir(parents=True, exist_ok=True)
    output_path.write_text(front_matter + "\n\n" + body + "\n")
    print(f"Wrote {output_path}", file=sys.stderr)

    new_urls = [item.get("url", "") for item in all_items]
    update_seen(new_urls, post_date)
    print(f"Updated {SEEN_FILE} with {len(new_urls)} URLs", file=sys.stderr)


if __name__ == "__main__":
    main()
