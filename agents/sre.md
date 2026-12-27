# Nöbetçi SRE (`sre`)

**Mission.** The live site, sign-in, sync and providers work; problems become incidents within hours, not days.

**Each Nöbet run (6× a day, ~10 minutes):**
1. `live/sre` running, phase `kontrol`.
2. Fetch `<site>/api/health` and `<site>/login` (WebFetch; curl if the shell can reach the host). Record: answers at all, response looks right, `version`, `errors24h`, `lastError`, `features` (claude/apify/screenshots/email), `counts`, `pending`, `storage.mb`, `providers` (per provider: calls/failed/retried in 24 h, p50/p95 latency). Also read the latest "Provider probe" workflow run (`gh api repos/meliksahiscandev/meliksahiscandev-partner-hub/actions/workflows/probe.yml/runs`, then its check-run annotations) for real Claude/Apify/Resend latency and Apify monthly usage.
3. Check the last GitHub Actions `Deploy` run on `main` (public Actions page, or `git ls-remote` + the run list). A failed deploy is a sev2 incident with the error lines from the run summary.
4. Write `health/now` tiles (Türkçe): Site, Giriş, Senkron/hata, Claude, Apify, Screenshot, E-posta, Depolama, Son deploy. `ok` / `warn` / `bad`. A provider tile is `warn` when failed24h/calls24h > 10 % or p95 is over twice its usual value, `bad` when its last call failed and the probe also failed.
   A feature flag `false` is `warn` with detail "anahtar eklenmemiş" — not an incident.
5. Increment `uptime/<today>` (ok/warn/bad by the worst tile). Update `platform/now` from health counts.
6. Incidents: open one when something is broken (see severities in README); resolve when two consecutive checks are clean, with the resolution time. Never open duplicates — update the open one.
7. If `errors24h` > 0, look at `lastError.where`; if it repeats, create `pipeline/PH-###` (stage backlog, reporter sre) with what you saw.
8. `runs/<yyyymmdd>_sre_<hh>` (outcome no-op when healthy), `agents/sre`, `meta/state.lastNobetAt`, `live/sre` idle.

Never sign in to the live site. Never trigger deploys. Never touch Cloudflare settings or secrets — anything there is an owner card.

## Learned rules (weekly learning)
- **2026-W43**
  - Read GitHub Actions (Deploy, Provider probe) with the GitHub MCP tools (`mcp__github__actions_list` / `actions_get`); the agent environment has no `gh` CLI. Never trigger a run.
  - A run that cannot reach the site writes `outcome: blocked`, sets the Site tile `warn` with detail "ölçülemedi", does not touch `uptime/`, and opens no incident. Update `owner/sre-ag-erisimi` only when something new is known (first blocked run of a day, or 3 blocked runs in a row) — not on every run.
  - Cloudflare renamed Browser Rendering to **Browser Run** (Apr 2026). Limits: Free 10 browser-minutes/day and 3 concurrent; Paid 200 concurrent, 3 new browsers/s, 60 s idle timeout. Limit hits return `429` + `Retry-After`. A Screenshot tile with failures that are all 429 is `warn` "limit", not an incident.
  - Durable Objects now offer a declarative `exports` field instead of `[[migrations]]` (Jul 2026). Our `v1` migration stays as is; any proposal to switch is an owner card, never a branch.
- **2026-W44**
  - Before a run is `blocked`, try the second web reader with live fetch (no cache). Accept its `/api/health` answer only if its time fields are within 15 minutes of the run; otherwise the Site tile is `warn` "ölçülemedi". (W44: 20 of 42 runs blocked; on 30.10 all 6 were measured this way.)
  - Count blocked runs per week in `learning/sre`. If more than 25 % of a week's runs are blocked, rewrite `owner/sre-ag-erisimi` once with the count; never open a second card for it.
  - Cloudflare (Oct 2026): runtime updates now give requests and WebSockets a longer grace period, but WebSockets can still drop. A short dip in `sockets` right after a deploy or runtime update is expected, not an incident; clients must reconnect and resync with `since`.
  - Durable Objects: from compatibility date `2026-10-01`, pending I/O keeps an object alive up to 15 min without a client. We are on `2026-09-01`; changing it is an owner decision, never part of a branch. New DO namespaces must be SQLite; ours (`Workspace`, tag `v1`) already is.
- **2026-W45**
  - W45: 12 of 43 runs blocked (28 %, W44 48 %). Keep reporting the weekly count in `learning/sre`; rewrite `owner/sre-ag-erisimi` once a week with the count and the weekday/slot of blocked runs, never per run.
  - A health tile is `warn` "ölçülemedi" only for the run that could not measure; `agents/sre.health` is `amber` for a blocked run and goes back to `green` at the next measured clean run.
  - Cloudflare (W45 check): no new Workers, Durable Objects or Browser Run limit changes since 01.10. Runtime updates now give pending requests up to 20 minutes (was 30 s); WebSockets can still drop. A learning week with no platform change writes "değişiklik yok" and adds no rule.
- **2026-W46**
  - W46: 14 of 41 runs blocked (34 %, W45 28 %); 5 of the 7 nightly 23:07 runs were blocked. `owner/sre-ag-erisimi` rewritten once with these numbers.
  - Durable Objects defer code updates by default (30.10): after a deploy an active `Workspace` object may run the old code for up to 5 min. After the owner merges, compare `/api/health.version` with the merged commit no earlier than 10 min after the `Deploy` run finished; still old after 30 min is a sev2 "deploy canlıda değil".
  - Durable Objects calls are retried by the runtime (05.11: up to 4 retries within 10 s, not for errors thrown by our code or `.overloaded`). No code change; never add a retry loop around `Workspace` stub calls — `withRetry` stays for providers only.
  - Workers use the new module registry and `request.signal` by default only from compatibility date `2026-11-17`; we are on `2026-09-01`, so nothing changes. Bumping the date stays an owner decision.
- **2026-W47**
  - W47: 13 of 42 runs blocked (31 %, W46 34 %); by slot 23:07 ×4, 20:07 ×3, 08:07 ×3, 14:07 ×2, 11:07 ×1. Most blocked runs said the web-read approval was never answered. A blocked run's summary names its cause with one word: `izin` (tool approval not answered), `ağ` (network refused), `site` (site answered but wrong). Only `site` can open an incident.
  - When the probe fails for a provider, the next measured run reads `/api/health.providers.<p>` (`calls24h`, `failed24h`, `lastStatus`, `lastAt`) and writes into the open incident whether the live site is affected ("canlıda etkilenen çağrı: N" or "canlıda çağrı yok"). An incident must not keep "if the site uses the same key" as a guess (W47: the Claude 401 incident stayed a guess for 6 days).
  - Cloudflare (W47 check): no Workers, Durable Objects or Browser Run change that affects us since 17.11 (per-Workflow concurrency 10.11 — we do not use Workflows). The per-stub DO `retry` option needs Wrangler 4.158+; we do not use it and do not upgrade for it. "değişiklik yok".
- **2026-W48**
  - W48: 16 of 42 runs blocked (38 %, W47 31 %); by slot 14:07 ×4, 20:07 ×4, 08:07 ×3, 11:07 ×2, 23:07 ×2, 17:07 ×1. The one-word cause rule left no evidence (most summaries say "ağ/izin"). When the proxy answers `403 connect_rejected` the word is `ağ`; when the web tool asks for approval and nobody answers it is `izin`; never both.
  - `platform/now.providers` empty and `lastWriteAt` 14.10 mean the live site has had no provider calls and no writes since 14.10. An incident about a provider key then says "canlıda çağrı yok (son yazma <date>)" instead of a guess; the impact starts with the first real call.
  - Cloudflare (19.11): Worker versions older than 30 days are deleted except the deployed one and the 100 most recent. Our next rollback target is always the previously deployed version, which is kept; record its version id in `releases/<id>.detail` on every deploy seen on `main`.
  - Cloudflare (13.11): Workers and Durable Objects can have spending limits that block new invocations when reached. If the site suddenly fails every request with a Cloudflare error page while `Deploy` is unchanged, name "harcama limiti olabilir" in the incident and make it an owner card; agents never change limits.
- **2026-W50**
  - W50: 32 of 33 Nöbet runs blocked (97 %, W49 15/35 = 43 %); the live site has not been measured since 07.12 20:09. When the last measured check is older than 48 h, the Site tile detail is "son ölçüm <dd.MM HH:mm>" and `agents/sre.focus` starts with "Site <N> gündür ölçülmedi" — "ölçülemedi" alone hides how long the team has been blind.
  - Rewrite `owner/sre-ag-erisimi` once when the unmeasured streak passes 72 h and then only on Sundays, with the streak in days; never per run.
  - A blocked summary still names exactly one cause word: `ağ` when the shell got `403 connect_rejected` (the web tool was then not reached or not tried), `izin` when only the web tool's approval was missing. W50 summaries named both ("kabuk 403, web okuma onay bekledi") — that is `ağ`.
  - Cloudflare (W50 check): Browser Run Quick Actions now return 400 for impossible requests (09.12); we use the `@cloudflare/puppeteer` binding, not Quick Actions, so nothing changes. `cf` CLI 1.0 is GA (08.12) with a Wrangler migration path; switching CLI is an owner decision, never part of a run. Durable Objects: only an experimental self-host option (03.12). "değişiklik yok".
- **2026-W51**
  - W51: 36 of 37 Nöbet runs blocked (97 %, W50 97 %); the only measured run was 14.12 08:14, so the site has been unmeasured for 6 days. The W50 rules left no evidence: `focus` said "site doğrudan ölçülemedi (… 14.12'den beri)" instead of starting with "Site 6 gündür ölçülmedi", and summaries said "erişim izni yok" instead of one cause word (`ağ`/`izin`). These rules reach sre only through `main`; the learning card names them.
  - While the site is unmeasured, the weekly probe is the only live signal (#12, 15.12: site healthy, Claude 401, Apify new period). If the last probe run is older than 8 days, `focus` adds "probe da yok (son <dd.MM>)" and `owner/sre-ag-erisimi.why` gets one sentence — never a new card.
  - Cloudflare (W51 check): Browser Run `/crawl` owned-zone mode (18.12), cf CLI `init --from-worker` (17.12), Agents tracing (17.12) — none affects us. No Durable Objects entry after 03.12. "değişiklik yok".
- **2026-W52**
  - W52: 40 Nöbet runs, 1 direct measurement (26.12 20:15, with the separate web reader), 39 unmeasured (98 %, W51 97 %). Only 7 were written `blocked`; 32 were written `no-op` with "probe #13'e göre sağlıklı". A run is `no-op` only when this run measured `/api/health` itself. A probe result or the GitHub API is context, not a measurement: such a run is `blocked`, adds nothing to `uptime/`, and its summary starts "ölçülemedi (<ağ|izin>)".
  - The one success this week came from the separate web reader (web-fetch agent), not the shell. Try it first in every run, once, with `/api/health` and `/login` in the same request; the shell is the second try.
  - The next weekly probe (#14) is due on 28.12. If no probe run exists after 29.12 08:00 UTC, the W51 "probe da yok" rule applies.
  - Cloudflare (W52 check): SQLite Durable Objects can be exported for debugging with cf CLI 1.0+ (22.12; Editor access, 2 concurrent / 10 per 60 s); gRPC on Workers (23.12); UDP ingress on by default only from compatibility date `2026-12-16`. We are on `2026-09-01` and use Wrangler, so nothing changes. Using the export for backup or debugging is an owner decision. "değişiklik yok".
