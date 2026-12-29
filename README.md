# Website Uptime and Core Web Vitals Monitor

A small Python project for Linux that watches websites and answers two questions:

- **Is the site up?** Checked every 5 minutes.
- **Is it fast and stable for visitors?** Checked every 6 hours with Google's PageSpeed Insights API.

Results are saved in SQLite and shown in a Streamlit dashboard. When something goes wrong, it sends one email per problem.

```
cron (5 min)   → uptime check ─┐
                               ├→ SQLite → dashboard
cron (6 hours) → vitals check ─┘     └───→ alert rules → email
```

## See it in two minutes

You need Python 3.12 or newer. No API key or email account is needed for this part.

```bash
git clone https://github.com/Vedantk1919/uptime-monitor.git
cd uptime-monitor
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m monitor.sample_data
.venv/bin/streamlit run dashboard.py
```

Open http://localhost:8501 and choose **Sample data**. It holds two weeks of made-up results:

| Sample site | What it shows |
|---|---|
| Sample shop | LCP became slower, so an alert is open |
| Sample blog | No INP, so TBT is shown instead. It also had a 3-hour outage |
| Sample office app | Down right now |

## Use it with real sites

1. **Choose the sites** in `config.yaml`. To add one, copy a block and change it. Then check the file:

   ```bash
   .venv/bin/python -m monitor.config
   ```

2. **Add your secrets.** Git ignores `.env`, so they stay on your computer.

   ```bash
   cp .env.example .env && chmod 600 .env
   ```

   | Setting | Where it comes from |
   |---|---|
   | `PAGESPEED_API_KEY` | Free: enable *PageSpeed Insights API* in Google Cloud, then create an API key |
   | `SMTP_USER`, `SMTP_PASSWORD` | Your Gmail address and a Gmail App Password (needs 2-Step Verification) |
   | `ALERT_TO` | Who gets the alerts |

3. **Run each check once.**

   ```bash
   .venv/bin/python -m monitor.uptime
   .venv/bin/python -m monitor.vitals
   ```

4. **Send a test email** (optional).

   ```bash
   .venv/bin/python -m monitor.alerts --test
   ```

## Run it automatically with cron

```bash
.venv/bin/python -m monitor.cron             # only shows the lines
.venv/bin/python -m monitor.cron --install   # adds them, after you type yes
.venv/bin/python -m monitor.cron --remove    # takes them out, after you type yes
```

Your other cron jobs are kept. Nothing runs while the computer is off, and the dashboard shows a gap for that time.

## The measurements

| Name | What it measures | Good | Poor | Type |
|---|---|---|---|---|
| LCP | Time until the main content appears | up to 2500 ms | above 4000 ms | Lab and real users |
| CLS | How much the page jumps around | up to 0.1 | above 0.25 | Lab and real users |
| INP | How fast the page reacts to clicks | up to 200 ms | above 500 ms | Real users only |
| TBT | How long the page is too busy to react | up to 200 ms | above 600 ms | Lab only |

- **Lab** is one simulated visit. It reacts at once, but varies a little between runs.
- **Real users** covers Chrome visits over the last 28 days. It is realistic but reacts slowly.

The two are saved and shown separately, and never compared with each other. If Google has no INP for a site, the dashboard shows TBT, labelled as a lab metric.

## When an alert is sent

| Problem | Rule |
|---|---|
| Site is down | 3 failed checks in a row |
| Lab LCP, CLS or TBT got worse | The rating dropped, **or** the value is at least 20% above normal, for 2 checks in a row |
| Real-user INP got worse | The rating dropped, for 2 checks in a row |

- **Normal** is the median of the 7 checks before those two. Vitals alerts therefore start after 9 checks, which is about 2 days.
- **Tiny lab changes are ignored:** less than 200 ms for LCP, 0.02 for CLS and 50 ms for TBT.
- **One email per problem.** The next email comes only if the problem ends and then happens again.
- **A downtime problem ends** after one good check. **A vitals problem ends** after 2 checks that are no longer worse than normal. If a slower speed lasts for days, it becomes the new normal and the problem ends that way.
- **If an email fails,** it is tried again at the next check.
- **If your own internet is down,** public sites are marked "unknown", not "down".

All these limits are in `config.yaml`.

## Demo: trigger a downtime alert

`demo_site.py` is a tiny website that runs only on your computer.

```bash
# Terminal 1
.venv/bin/python demo_site.py

# Terminal 2
.venv/bin/python -m monitor.uptime     # the demo site is up
```

Press Ctrl+C in terminal 1, then run the check in terminal 2 three more times. The third failure opens a problem and sends the email, if email is set up. The dashboard shows it under **Local demo site**.

When you are not doing the demo, set `enabled: false` for this site in `config.yaml`. Otherwise it counts as down.

## Tests

```bash
.venv/bin/python -m pytest
```

The tests never use the internet, send email or touch your crontab.

## Files

| File | Job |
|---|---|
| `config.yaml` | Sites and limits |
| `.env.example` | Blank form for the secrets |
| `dashboard.py` | The Streamlit page |
| `demo_site.py` | The local demo website |
| `monitor/config.py` | Reads and checks the settings |
| `monitor/storage.py` | Saves results in SQLite |
| `monitor/uptime.py` | Uptime checks |
| `monitor/vitals.py` | Core Web Vitals checks |
| `monitor/alerts.py` | Alert rules and email |
| `monitor/history.py` | Prepares data for the charts |
| `monitor/sample_data.py` | Makes the sample data |
| `monitor/cron.py` | Shows or installs the cron lines |
| `monitor/logging_setup.py` | Writes the logs |

The database is in `data/` and the logs are in `logs/`. Both are created when needed and ignored by git.

## If something does not work

| What you see | What to do |
|---|---|
| `Problem in config: ...` | The message names the setting to fix in `config.yaml` or `.env` |
| `HTTP 400: API key not valid` | Check `PAGESPEED_API_KEY` in `.env` |
| `alert(s) not emailed` | Fill in the three email settings in `.env` |
| `Email failed` | For Gmail, use an App Password, not your normal password |
| Nothing new on the dashboard | Look in `logs/uptime.log` and `logs/vitals.log`. Crashes under cron are in `logs/cron.log` |

## Limits

- PageSpeed can only test public websites. Sites on a private network can have uptime checks only.
- An outage shorter than 5 minutes can be missed, because checks run every 5 minutes.
- A site counts as up if it answers without an error. The text on the page is not checked.
