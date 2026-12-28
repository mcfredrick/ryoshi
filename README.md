# Ryoshi

A daily quantum computing digest at https://quantum.dayjob.dev/, written by free LLMs on OpenRouter and published with Hugo on GitHub Pages. Built from the tenkai.blog pipeline.

## How it runs

- `.github/workflows/daily-post.yml` runs at 10:00 UTC (retries at 15:00 and 20:00 only if the first run failed).
- `agents/research_agent.py` reads the sources in `agents/sources.py` and keeps items scored 7+ by the research model.
- `agents/writing_agent.py` writes the post, a synthesis, a QC pass and fixes. With fewer than 4 good items there is no post that day.
- `agents/validate_post.py` gates the commit. The bot commits the post and `agents/seen.json` (60-day dedupe) to `main`, then `publish.yml` builds and deploys to the `gh-pages` branch.

## Sources and their terms

| Source | Why it's allowed |
|---|---|
| arXiv quant-ph RSS | Metadata is CC0; one request a day is far under the 1 request / 3 s limit. Links go to arXiv abstract pages. |
| GitHub release feeds (Qiskit, Cirq, Stim, PennyLane, Braket SDK, tket, CUDA-Q, Q#, Ocean, pyQuil) | Public Atom feeds; GitHub's terms allow this outside spam. |
| GitHub search API | Public API with the workflow's own token. |
| Hacker News (Algolia search API) | Public API. Brings in vendor news as links. |
| Google research blog RSS | A feed Google publishes; we read titles and summaries and link to the post. |

Not used: ibm.com, ionq.com, aws.amazon.com blogs and thequantuminsider.com. Their terms forbid robots, data gathering or commercial reuse.

## Setup (once)

1. Repo secret `OPENROUTER_API_KEY`.
2. Settings → Pages → deploy from branch `gh-pages`, root, custom domain `quantum.dayjob.dev`.
3. DNS: `CNAME quantum → mcfredrick.github.io` (DNS only, not proxied).

## Recovering a bad post

Delete the post, then run the workflow by hand with `skip_research: true` to reuse yesterday's research artifact.
