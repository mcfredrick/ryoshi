"""Source fetchers for the research agent. Each returns a list of {title, url, text} dicts.

Only sources whose terms allow automated reading are used. Vendor sites such as
ibm.com, ionq.com, aws.amazon.com and thequantuminsider.com forbid robots or
commercial reuse in their terms, so their news reaches the digest through the
Hacker News links and the vendors' own GitHub release feeds instead.
"""

import os
import re
import sys
from datetime import datetime, timedelta, timezone
from typing import Any

import feedparser
import httpx

HEADERS = {"User-Agent": "ryoshi-bot/1.0 (+https://quantum.dayjob.dev/)"}
TIMEOUT = 20
RELEASE_MAX_AGE_DAYS = 14

QUANTUM_KEYWORDS = re.compile(
    r"\b(qubits?|quantum (?:comput\w*|advantage|supremacy|processor|hardware|software|"
    r"algorithm\w*|error|circuit\w*|network\w*|sensing|memory|chip\w*|simulat\w*)|"
    r"error.correct\w*|fault.toleran\w*|logical qubits?|surface codes?|decoder\w*|"
    r"superconducting|trapped.ions?|neutral.atoms?|photonic|spin qubits?|topological|"
    r"annealing|annealer|variational|qaoa|vqe|post.quantum|qiskit|cirq|pennylane|"
    r"tket|braket|cuda.quantum|cuda-q)\b",
    re.IGNORECASE,
)

RELEASE_REPOS = [
    "Qiskit/qiskit",
    "quantumlib/Cirq",
    "quantumlib/Stim",
    "PennyLaneAI/pennylane",
    "amazon-braket/amazon-braket-sdk-python",
    "CQCL/tket",
    "NVIDIA/cuda-quantum",
    "microsoft/qsharp",
    "dwavesystems/dwave-ocean-sdk",
    "rigetti/pyquil",
]


def _get(url: str, **kwargs) -> httpx.Response | None:
    try:
        headers = kwargs.pop("headers", HEADERS)
        r = httpx.get(url, headers=headers, timeout=TIMEOUT, follow_redirects=True, **kwargs)
        r.raise_for_status()
        return r
    except Exception as e:
        print(f"  fetch failed {url}: {e}", file=sys.stderr)
        return None


def _parse_feed(url: str) -> list:
    r = _get(url)
    return feedparser.parse(r.content).entries if r else []


def _is_recent(entry, max_age_days: int, now: datetime) -> bool:
    stamp = entry.get("updated_parsed") or entry.get("published_parsed")
    if not stamp:
        return False
    when = datetime(*stamp[:6], tzinfo=timezone.utc)
    return now - when <= timedelta(days=max_age_days)


def _quality_score(repo: dict, now: datetime) -> float:
    """0-1 score from signals in the GitHub search response, so no extra requests are needed."""
    stars = repo.get("stargazers_count", 0)
    forks = repo.get("forks_count", 0)
    created_at = datetime.fromisoformat(repo.get("created_at", "1970-01-01T00:00:00Z").replace("Z", "+00:00"))
    pushed_at = datetime.fromisoformat(repo.get("pushed_at", "1970-01-01T00:00:00Z").replace("Z", "+00:00"))
    age_days = max((now - created_at).days, 1)

    score = 0.0
    velocity = stars / age_days
    if velocity >= 5:
        score += 0.30
    elif velocity >= 1:
        score += 0.20
    elif velocity >= 0.3:
        score += 0.10
    if stars and forks / stars >= 0.05:
        score += 0.15
    if (now - pushed_at).days <= 14:
        score += 0.15
    if repo.get("description"):
        score += 0.15
    if repo.get("license"):
        score += 0.10
    if stars >= 20:
        score += 0.15
    return min(score, 1.0)


def arxiv_quant_ph() -> list[dict]:
    """New quant-ph submissions, keeping the ones about quantum computing.

    arXiv metadata is CC0. Its terms allow one request every 3 seconds; this is one request a day.
    """
    results = []
    for entry in _parse_feed("https://rss.arxiv.org/rss/quant-ph"):
        title = entry.get("title", "")
        summary = entry.get("summary", "")
        if not QUANTUM_KEYWORDS.search(title + " " + summary):
            continue
        results.append({"title": title, "url": entry.get("link", ""), "text": summary})
    return results[:40]


def github_quantum_releases(now: datetime | None = None) -> list[dict]:
    """Recent releases of the main open-source quantum SDKs, via GitHub's Atom feeds."""
    now = now or datetime.now(timezone.utc)
    results = []
    for repo in RELEASE_REPOS:
        for entry in _parse_feed(f"https://github.com/{repo}/releases.atom")[:3]:
            if not _is_recent(entry, RELEASE_MAX_AGE_DAYS, now):
                continue
            results.append({
                "title": f"{repo}: {entry.get('title', '')}",
                "url": entry.get("link", ""),
                "text": re.sub(r"<[^>]+>", " ", entry.get("summary", ""))[:400],
            })
    return results


def github_new_quantum_projects(since_days: int = 30, score_threshold: float = 0.5) -> list[dict]:
    """New or busy open-source quantum projects from the GitHub search API."""
    now = datetime.now(timezone.utc)
    since = (now - timedelta(days=since_days)).strftime("%Y-%m-%d")
    queries = [
        f"topic:quantum-computing pushed:>{since} stars:>10",
        f"topic:qiskit pushed:>{since} stars:>10",
        f"quantum in:name,description created:>{since} stars:>10",
    ]
    token = os.environ.get("GH_TOKEN", "")
    headers = {**HEADERS, "Authorization": f"Bearer {token}"} if token else HEADERS

    seen: set[str] = set()
    results = []
    for query in queries:
        r = _get(
            "https://api.github.com/search/repositories",
            params={"q": query, "sort": "stars", "order": "desc", "per_page": 30},
            headers=headers,
        )
        if not r:
            continue
        for repo in r.json().get("items", []):
            url = repo.get("html_url", "")
            if not url or url in seen or _quality_score(repo, now) < score_threshold:
                continue
            seen.add(url)
            desc = repo.get("description") or ""
            results.append({
                "title": repo.get("full_name", ""),
                "url": url,
                "text": f"Stars: {repo['stargazers_count']}, Forks: {repo['forks_count']}. {desc}",
            })
    return results


def hacker_news_quantum() -> list[dict]:
    """Quantum stories that got traction on Hacker News in the last week (public Algolia API)."""
    week_ago = int((datetime.now(timezone.utc) - timedelta(days=7)).timestamp())
    results = []
    for query in ("quantum computing", "qubit"):
        r = _get(
            "https://hn.algolia.com/api/v1/search",
            params={
                "tags": "story",
                "query": query,
                "numericFilters": f"points>20,created_at_i>{week_ago}",
                "hitsPerPage": 15,
            },
        )
        if not r:
            continue
        for hit in r.json().get("hits", []):
            results.append({
                "title": hit.get("title", ""),
                "url": hit.get("url") or f"https://news.ycombinator.com/item?id={hit.get('objectID')}",
                "text": f"Points: {hit.get('points', 0)}, Comments: {hit.get('num_comments', 0)}",
            })
    return results


def google_research_quantum() -> list[dict]:
    """Quantum posts from Google's research blog RSS feed."""
    results = []
    for entry in _parse_feed("https://blog.google/innovation-and-ai/technology/research/rss"):
        title = entry.get("title", "")
        summary = re.sub(r"<[^>]+>", " ", entry.get("summary", ""))
        if not QUANTUM_KEYWORDS.search(title + " " + summary):
            continue
        results.append({"title": title, "url": entry.get("link", ""), "text": summary[:400]})
    return results


ALL_SOURCES: dict[str, Any] = {
    "arxiv": arxiv_quant_ph,
    "sdk_releases": github_quantum_releases,
    "github_projects": github_new_quantum_projects,
    "hacker_news": hacker_news_quantum,
    "google_research": google_research_quantum,
}
