# Upstream Watch & Sync

Automated ledger tracking upstream repositories whose connectors, skills, or scraping
patterns have been adapted into `super-crawl`.

- Last synced: `2026-12-19T01:43:32.587759+00:00`
- Check command: `super-crawl-upstreams --check` (or `python3 scripts/sync_upstreams.py --check`)
- Sync command: `super-crawl-upstreams --sync` (or `bash scripts/update.sh --sync-upstreams`)

## Tracked Upstreams

| ID | Repo | License | Pinned Commit | Commit Date | Integrated Modules |
|---|---|---|---|---|---|
| `muse-tan` | [nyanshiba/muse-tan](https://github.com/nyanshiba/muse-tan) | MIT | `100f170` | `2026-12-19T09:09:12+09:00` | `src/super_crawl/adapters/x_thread.py`, `src/super_crawl/adapters/x_twitter.py`, `src/super_crawl/adapters/instagram.py` |

## Integrated Features & Newly Discovered Modules

### `muse-tan` (`nyanshiba/muse-tan` @ `100f170`)

- Latest synced commit: `x_thread: CONNECTOR direct-network note — distinguish SWG inspection from the permission gate`
- Mirror directory: `vendor/upstreams/muse-tan/`
- Integrated capabilities:
  - Browser-free X thread reconstruction (up-walk to root, down-walk candidate probing, ancestor/reply/quote split)
  - Long-form Note Tweet full-text recovery and X Article Draft.js block + code-block splicing + t.co expansion
  - Instagram anonymous /embed/captioned/ edge_sidecar_to_children carousel multi-media extraction and og:image fallback
- Untracked modules present in `watch_dirs` (candidates for future review):
  - `workspace/custom-connectors/custom.milestone-star`
  - `workspace/custom-skills/ios_pdf_reading`
  - `workspace/custom-skills/muse_mail_watcher`
  - `workspace/custom-skills/opencode_delegation`
  - `workspace/custom-skills/pending_box`
  - `workspace/custom-skills/space_live_data`
