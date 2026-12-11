# Postmortem: the IBGE API flapped all night, and StatusBR split it into 27 events

- **Date:** night of 10–11 Dec 2026
- **Service:** IBGE localities API (`servicodados.ibge.gov.br`), one of the
  five monitored services. Not run by StatusBR.
- **Duration:** 8 h 30 min, from 23:18 to 07:48 Brasília (02:18–10:48 UTC)
- **What failed:** 54 of 102 checks (53%), almost all with HTTP 520
- **Impact on StatusBR:** none on its own health. The page showed the night
  as 14 outages and 13 one-off failures, and IBGE changed the headline 68
  times.
- **Status:** IBGE stable since 07:48. StatusBR's action items are open.

This is a report from the outside. StatusBR saw the symptoms, check by check.
Only IBGE can see the cause. The part StatusBR owns is how it showed what it
saw, and that part is written blameless. Times are Brasília (UTC−3).

## Summary

From 23:18 the IBGE API started failing about every other request with HTTP
520. It did not fail all at once, and it did not slow down. Answers came back
fast, either correct or as an error. This went on for eight and a half hours
and stopped at 07:48.

The other four services, checked from the same server in the same minutes,
did not fail, so the problem was not on our side. The 520 code comes from
Cloudflare, which sits in front of the API. Cloudflare received the requests
but did not get a valid answer from IBGE's own server behind it.

StatusBR recorded every check. But its rule, "two failures in a row are an
outage, one is a blip", was built for services that go down and come back.
A service that fails half the time turned one long problem into 27 short
events, and made the headline switch between green, amber and red all night.

## The night, one check every 5 minutes

`X` HTTP 520, `T` no answer in 10 seconds, `.` OK.

```text
Brasília  :03 :08 :13 :18 :23 :28 :33 :38 :43 :48 :53 :58
10/12 23h  .   .   .   X   X   X   X   .   .   X   X   X
11/12 00h  .   .   X   .   X   .   .   .   .   .   X   .
11/12 01h  X   X   X   X   .   X   .   T   .   .   .   .
11/12 02h  .   .   .   X   .   X   X   X   .   X   X   X
11/12 03h  .   .   X   .   X   X   X   X   .   X   X   .
11/12 04h  .   .   X   X   .   X   X   .   X   X   .   .
11/12 05h  X   X   .   X   .   .   X   .   .   .   .   X
11/12 06h  .   X   .   X   .   .   .   X   X   X   X   X
11/12 07h  X   .   X   X   .   X   .   X   X   .   .   .
```

## Impact

- **People and systems using the API:** in our checks, about every other
  request failed for 8½ hours. The errors were fast (median 72 ms), so a
  caller got an error at once instead of waiting. It happened overnight,
  when traffic is usually lowest.
- **StatusBR:** nothing broke. Its own alarms stayed quiet, which was correct,
  because they watch StatusBR and not the services it monitors. The page
  reported the problem, but in pieces (see below). IBGE's uptime on the page
  dropped to 80.9% for the last 24 hours.

## Timeline

| Time (Brasília) | Event |
|---|---|
| 22:33–23:13 | Normal: HTTP 200, answers in about 50 ms. |
| 23:18 | First HTTP 520. |
| 23:23 | Second failure in a row: first confirmed outage. The headline turns red. |
| 23:38 | One check passes: outage over, headline green. Failures start again at 23:48. |
| 00:00–07:43 | The same pattern all night: 3 to 7 of the 12 checks fail every hour. |
| 01:38 | The only failure that is not a 520: no answer within 10 seconds. |
| 01:43–02:13 | Longest healthy stretch inside the episode: 35 minutes. |
| 06:38–07:08 | Longest outage: 6 failures in a row, 30 minutes. |
| 07:43 | Last failure. |
| 07:48 | Check passes and every check since has passed. **Over.** |
| ~09:40 | Noticed on the page while checking an unrelated deploy. Nothing alerts on monitored services yet. |
| ~10:00 | Raw checks read from the database. One request confirms Cloudflare in front of the API. |

## What the data shows, and what it cannot show

### What we know

1. **It was not StatusBR's server or network.** From 22:00 to 09:00 each
   service was checked 132 times. Receita Federal, Meu INSS and Correios had
   no failures. gov.br had one, at 02:03 (the connection closed mid-answer),
   unrelated to IBGE. The other services checked in the same minutes act as a
   control group.
2. **Our requests reached Cloudflare every time.** The API answers through
   Cloudflare. One request the same morning showed `server: cloudflare` and a
   request id ending in `GRU`, the São Paulo data center. A 520 is an answer that Cloudflare itself writes. So
   DNS, the connection and HTTPS up to Cloudflare all worked. According to
   [Cloudflare's documentation](https://developers.cloudflare.com/support/troubleshooting/http-status-codes/cloudflare-5xx-errors/error-520/),
   a 520 means the server behind it, IBGE's, returned an empty, unknown or
   unexpected response.
3. **IBGE's server was not overloaded or slow.** 50 of the 53 errors came back
   in under 150 ms. The successful answers during the episode were as fast as
   before it (median 50 ms, against 56 ms). Cloudflare has separate codes for
   a server that does not answer in time (522, 524), and those never appeared.
4. **The failure rate was steady.** Every hour from midnight to 07:00 had
   between 3 and 7 failures out of 12, with no peak and no trend, at the time
   of day when traffic is usually lowest. It did not follow load.
5. **Nothing was cached.** In that same request, Cloudflare marks the
   response `DYNAMIC`, so every request goes through to IBGE's server. A cache could have hidden the
   errors.

### What we cannot know from outside

- **The cause.** Fast, steady errors on about half the requests fit, for
  example, one of two servers behind a load balancer being broken, or a night
  job that left something half working. These are guesses that fit the data.
  Only IBGE's logs can say.
- **Whether everyone saw it.** StatusBR checks from one place, so its requests
  go through Cloudflare's São Paulo data center. Users served by another
  Cloudflare data center may have seen something different. A second check
  location would tell.

## How StatusBR showed it

The rule: one failed check is shown as an isolated failure, because it can be
our own network; two in a row is an outage. That rule is right for a service
that goes down and comes back. Last night it fell short in three ways:

- **One problem became 27 events:** 14 outages of 10 to 30 minutes and 13
  isolated failures. The outages add up to 3 h 25 min, but the service was
  unreliable for 8 h 30 min. Each number is correct, but neither describes
  the night.
- **The headline flapped.** IBGE alone changed it 68 times overnight: amber
  "pode estar fora do ar" 27 times and red "está fora do ar" 14 times, with green "Tudo no
  ar" in between. A visitor at 03:30 read "fora do ar"; at 03:45, "Tudo no
  ar". Both were true for that moment, but neither described the night.
- **The reason text was wrong.** The page said "o servidor do site respondeu
  com erro interno (código 520)". A 520 is not IBGE's server reporting an
  internal error. It is Cloudflare reporting that IBGE's server gave it no
  valid answer. The text treats every 5xx code the same.

## What went well

- **Complete data.** Every 5-minute check was recorded, with no gaps, so the
  night could be rebuilt check by check, with response times.
- **The other four services proved our side healthy** without any guessing.
- **The checker stayed polite.** It did not retry faster while IBGE was
  failing: still one request every 5 minutes.
- **The page stayed readable.** The outage list had been redesigned the same
  morning to group outages by service and day. A list of 15 paragraphs
  became two closed rows, "IBGE: 14 quedas" and "gov.br: 1 queda" (an
  unrelated timeout the afternoon before).

## What went badly

- A flapping service was split into 27 events, and the outage total
  understated its length by more than half.
- The headline swung between green and red for 8½ hours.
- The reason text blamed IBGE's server for an error written by Cloudflare.

## Action items

| Action | Status |
|---|---|
| Detect flapping: join failures separated by short healthy stretches into one "instável" (unstable) period, with its start, end and failure rate, and show "instável" in the headline instead of switching. The rule needs a threshold chosen from data. On this night, "ends after 30 calm minutes" would split it in two (the longest calm stretch was 35 minutes); 60 minutes keeps it as one. | Done, 11 Dec 2026: three failures less than 60 minutes apart; ends after 60 calm minutes. Replaying this night: one period of 8 h 30 min (54 failures, 53%) and 8 headline changes instead of 68 |
| Explain Cloudflare's own codes (520–527, 530) in plain words, saying that the server behind Cloudflare failed | Done, 11 Dec 2026 |
| Save which data center of the site's delivery network answered (Cloudflare's `cf-ray`, CloudFront's `x-amz-cf-pop`), so a report can say where an error was seen | Done, 11 Dec 2026: on every check, in a new `edge` column |
| Check from a second location, to tell a global problem from a regional one | Planned (on the roadmap) |

## Lessons

1. **An error code says who is talking.** A 520 is written by Cloudflare,
   about IBGE's server. Knowing which layer wrote an error is half the
   diagnosis.
2. **A control group beats a guess.** Other services checked from the same
   place in the same minute separate "them" from "us" in seconds.
3. **Up and down are not enough.** A service that fails half its requests is
   neither. Without a state for that, the page swings and the totals
   understate.
4. **From outside, describe the symptoms precisely and label guesses as
   guesses.** The cause belongs to whoever has the logs.
