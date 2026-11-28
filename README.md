# PulseSurvey

**Collect feedback. Understand it instantly.**

A survey and analytics web app written in pure Python (standard library only, nothing to `pip install`). It works as a website, installs as an app on phones and computers, and deploys to **Vercel**.

## Features

- Validated survey form (name optional, so responses can be anonymous) and thank-you page
- Live results: totals, average and median age, average satisfaction, bar charts, a donut chart and age groups
- Most common answer for every question (ties handled)
- Admin page: search, filter, sort, delete, clear all and CSV export
- Dark and light theme, remembered between visits
- **Install app** button, standalone full-screen mode, app icon, shortcuts and an offline page
- Home, About with FAQ, Privacy, and custom 404 / error pages
- PNG app icons (including an iPhone home-screen icon), so installing looks right everywhere

## Project structure

```
api/index.py   # the whole application (also the Vercel entry point)
vercel.json    # sends every URL to api/index.py
survey.py      # tiny helper so you can run it locally with `python survey.py`
README.md
.gitignore
.vercelignore  # keeps the local-only helper out of the deployment
```

## Run locally

Requires Python 3.9 or newer.

```bash
python survey.py
```

Your browser opens at http://localhost:8000. Responses are saved to `survey_responses.csv` next to the files. Press `Ctrl+C` to stop.

## Deploy on Vercel

Vercel runs your code in short-lived serverless functions, so it **cannot keep a CSV file**. This version stores responses in a free **Upstash Redis** database instead, reached over HTTPS with Python's standard library. Nothing extra to install.

1. **Upload to GitHub.** Create a repository and upload this whole folder, keeping the `api` folder as it is.
2. **Import into Vercel.** On vercel.com choose *Add New → Project*, pick the repository and click *Deploy*. Leave the framework as **Other** and don't change any build settings.
3. **Add free storage.** In your Vercel project open the *Storage* tab (or the Marketplace), add **Upstash Redis** and connect it to the project. Vercel adds the connection variables for you (`KV_REST_API_URL` / `KV_REST_API_TOKEN` or `UPSTASH_REDIS_REST_URL` / `UPSTASH_REDIS_REST_TOKEN`).
4. **Set your admin key.** In *Settings → Environment Variables* add `SURVEY_ADMIN_KEY` with a strong secret of your choice. This step is required: on a public server the Responses page, CSV export and delete tools stay **locked** until a key exists, so nobody can wipe your data.
5. **Redeploy.** In *Deployments*, redeploy the latest build so the new variables take effect.

Open your `.vercel.app` address. You will see a 🔑 button for admin sign-in, and an **Install app** button in the header. Installing works because Vercel serves the site over HTTPS.

Prefer the command line? Install the Vercel CLI and run `vercel` inside this folder instead of steps 1 and 2.

> If storage is not connected, the Responses page shows a "Temporary storage" warning. Responses would then live in `/tmp`, which Vercel erases and does not share between function instances, so connect Redis before sharing the link.

## Settings

All optional environment variables:

| Variable | Purpose |
| --- | --- |
| `SURVEY_ADMIN_KEY` | Secret that protects the Responses page, export and deletion (required when hosted; optional on your own computer) |
| `UPSTASH_REDIS_REST_URL`, `UPSTASH_REDIS_REST_TOKEN` | Permanent storage (`KV_REST_API_URL` / `KV_REST_API_TOKEN` also work) |
| `SURVEY_CSV` | CSV file used when Redis is not configured (local use) |
| `PORT`, `HOST` | Port and address when running on a normal server |

## Install as an app

| Device / browser | How |
| --- | --- |
| Chrome, Edge, Android | Click **Install app** and accept the prompt |
| iPhone / iPad (Safari) | **Share → Add to Home Screen** |
| Other browsers | Browser menu → **Install app** / **Add to Home screen** |

## How it works

- Answers are tallied with dictionaries; percentages and averages ignore blank, invalid and non-finite values.
- Validation: age 10 to 120, satisfaction 1 to 5, and every choice must be an allowed option. A blank name is saved as "Anonymous".
- Storage is chosen automatically: Redis when configured, otherwise a CSV file.
- Timestamps are stored in UTC. All user text is HTML-escaped, and names that look like spreadsheet formulas are neutralised in the CSV export. The admin cookie is `HttpOnly`, `SameSite=Strict` and `Secure` on Vercel, and keys are compared in constant time.
- If storage fails, visitors see a friendly error page instead of a crash.

## Privacy

Only what is typed into the survey (optional name, age, answers) and the submission time is stored. Nothing is sent to third parties apart from your own Upstash database.

## Limitations and ideas

One fixed survey, one admin key instead of accounts, and simple list storage suited to small and medium surveys. Possible next steps: custom questions, multiple surveys, trends over time, CSV import and translations.

## Tech stack

Python 3 (standard library only), HTML, CSS and a few lines of JavaScript for the theme toggle and app installation.
